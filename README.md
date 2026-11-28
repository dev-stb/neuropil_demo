# npchat — a backend chat app on neuropil

`npchat` is a **backend chat application** built on
[**neuropil**](https://gitlab.com/pi-lar/neuropil), the secure, decentralized
messaging mesh. It exposes a small **REST + WebSocket API** to chat clients
and uses neuropil as the transport underneath, so:

- chat **rooms map to neuropil subjects** (`npchat.room.<room>`),
- messages are **published onto the neuropil mesh** and received back,
- **multiple `npchat` backend instances** joined into the same neuropil mesh
  relay messages to each other, and
- all neuropil traffic is **end-to-end encrypted / signed** by the library
  (see neuropil's docs); the backend accepts all peers in its own trust
  domain.

```
                ┌──────────────┐   WebSocket / REST   ┌────────────┐
   chat client ─┤              ├──────────────────────┤            │
                │   npchat     │   npchat.room.<room> │  neuropil  │──┐
   chat client ─┤   backend    ├──────────────────────┤   mesh     │  │ other
                └──────────────┘                      └────────────┘  │ npchat
                                                                       │ backend
                                                                       ▼
                                                                  relayed msg
```

## Requirements

- C toolchain (`gcc`/`clang`, `make`), `ninja`, **CMake ≥ 3.25**,
- **libsodium** (`libsodium-dev`),
- Python ≥ 3.9 with `pip`.

The neuropil C library and its Python CFFI binding are **vendored** under
`vendor/neuropil` (see [Provenance](#provenance)) and built locally — no
network fetch at build time.

## Build

```bash
# 1. build libneuropil + python binding
./scripts/build_neuropil.sh

# 2. install app deps
pip install -r requirements.txt        # or: pip install .
```

`scripts/build_neuropil.sh` configures the vendored neuropil, builds
`libneuropil.so`, then compiles the CFFI `_neuropil` extension. It uses a
`Debug` build of neuropil by default because neuropil currently relies on
`assert(...)` side effects in `np_token_factory`; set `NP_BUILD_TYPE=Release`
to override (the vendored source also patches those call sites to be
NDEBUG-safe).

## Run

```bash
./scripts/run.sh                 # uvicorn on 0.0.0.0:8000
PORT=8080 ./scripts/run.sh
```

`scripts/run.sh` sets `PYTHONPATH` + `LD_LIBRARY_PATH` for the vendored
neuropil, builds it on first run, and starts `uvicorn npchat.main:app`.

A **bundled web chat UI** ships in `frontend/` (no build step) and is served
at **`/`** — open `http://127.0.0.1:8000/` in a browser. It talks to the
same REST + WebSocket API.

### Configuration (env)

| var | default | meaning |
|-----|---------|---------|
| `PORT` / `HOST` | `8000` / `0.0.0.0` | HTTP/WebSocket listen |
| `NP_HOST` | `127.0.0.1` | neuropil listen interface |
| `NP_PORT` | `4242` | neuropil port |
| `NP_PROTO` | `tcp4` | neuropil transport (`tcp4`/`udp4`) |
| `NP_BOOTSTRAP` | _(none)_ | neuropil connect string to join a mesh |
| `NP_N_THREADS` | `4` | neuropil worker threads |
| `NP_LOG_FILE` | _(none)_ | neuropil log file |
| `CHAT_HISTORY` | `200` | per-room history kept |

### Run two instances in one mesh

```bash
# A
PORT=8081 NP_PORT=4242 ./scripts/run.sh &
A_ADDR=$(curl -s localhost:8081/identity | python3 -c 'import sys,json;print(json.load(sys.stdin)["address"])')
# B joins A
PORT=8082 NP_PORT=4243 NP_BOOTSTRAP="$A_ADDR" ./scripts/run.sh &
```

Post a message to A on a room; clients connected to **B** on the same room
receive it (allow time for neuropil intent propagation, ~seconds).

## API

### REST

| method | path | body | description |
|--------|------|------|-------------|
| `GET` | `/health` | — | liveness |
| `GET` | `/identity` | — | neuropil fingerprint, address, mesh status |
| `GET` | `/rooms` | — | list rooms |
| `POST` | `/rooms/{room}/join` | — | create/join a room |
| `GET` | `/rooms/{room}` | — | room info (members, message count) |
| `POST` | `/rooms/{room}/messages` | `{"sender":"alice","text":"hi"}` | send a message |
| `GET` | `/rooms/{room}/messages?limit=N` | — | room history |

### WebSocket

`WS /ws/{room}?sender=alice`

- on connect, recent history is sent as `{"type":"history","message":{...}}`;
- server→client chat frames are `{"type":"message","id","room","sender","text","ts"}`;
- client→server: send either **plain text** or a JSON frame
  `{"sender":"alice","text":"hi"}`.

### Message shape

```json
{ "type": "message", "id": "<uuid>", "room": "general",
  "sender": "alice", "text": "hello", "ts": 1795876602.378 }
```

`id` is a unique UUID; the backend **de-duplicates** messages seen both
locally and echoed back from the mesh.

## Architecture

- `npchat/mesh.py` — `NeuropilMesh`: owns one `neuropil.NeuropilNode`, runs
  `np_run` on a dedicated pump thread, configures **message-exchange
  properties** (`NP_MX_PROSUMER`, `NP_MX_ACK_DESTINATION`, `intent_ttl`,
  `intent_update_after`, `max_retry`), and dispatches incoming messages to
  per-subject callbacks. Thread-safe.
- `npchat/chat.py` — `ChatBackend`: rooms, history, local WebSocket fan-out,
  mesh relay, and de-duplication.
- `npchat/main.py` — FastAPI app (`REST` + `WebSocket`), lifespan wiring,
  env config; hops mesh callbacks onto the asyncio loop with
  `loop.call_soon_threadsafe`.


## Container

A `Containerfile` (single-stage `python:3.13-slim`, builds vendored neuropil,
no network at runtime) is provided:

```bash
docker build -f Containerfile -t npchat .        # or: podman build ...
docker run --rm -p 8000:8000 -p 4242:4242 npchat # HTTP :8000, neuropil :4242
```

Same env vars apply (`PORT`, `NP_HOST`, `NP_PORT`, `NP_PROTO`, `NP_BOOTSTRAP`,
`CHAT_HISTORY`, ...).

## Agent / contributor guide

See **`AGENTS.md`** for repository layout, conventions, build/test commands,
threading rules, vendored-patch notes, and security notes.

## Tests

```bash
PYTHONPATH=$PWD:$PWD/vendor/neuropil/bindings/python_cffi \
LD_LIBRARY_PATH=$PWD/vendor/neuropil/build \
python3 -m pytest tests -q
```

Covers subject sanitisation, local delivery + de-dup, peer fan-out, a **real
two-node neuropil mesh** exchanging a room message, and FastAPI REST +
WebSocket round-trips.

## Provenance

The neuropil source is vendored at `vendor/neuropil`, taken from
<https://gitlab.com/pi-lar/neuropil> (project **`pi-lar/neuropil`**,
`neuropil 1.1.0`, license **OSL-3.0**, with its `ext_tools` submodules).
Local patches applied on top of upstream:

1. `CMakeLists.txt`: removed a duplicated `add_executable(neuropil_identity …)`
   target (CMake configure error).
2. `src/np_keycache.c`: removed a stray UTF-8 byte inside a C operator
   (`|| \xC2\xA0`).
3. `src/np_token_factory.c`: hoisted `np_cryptofactory_by_public` /
   `np_cryptofactory_by_secret` calls out of `assert(...)` in
   `__np_token_factory_derive` so they still run under `-DNDEBUG`
   (Release) builds; the calls have a required side effect.

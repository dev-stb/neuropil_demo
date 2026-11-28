# AGENTS.md — npchat

Guidance for AI agents and contributors working in this repository.

## What this project is

**`npchat`** — a backend chat application built on
[neuropil](https://gitlab.com/pi-lar/neuropil). Chat **rooms map to neuropil
subjects**; messages are published onto and received from a secure,
decentralized neuropil mesh. Clients talk to the backend over a small
**REST + WebSocket** API.

`neuropil` (C, `neuropil 1.1.0`, OSL-3.0) is **vendored** at
`vendor/neuropil`, including its `ext_tools` submodules. We use its Python
**CFFI binding** (`vendor/neuropil/bindings/python_cffi`).

## Repository layout

```
npchat/
  __init__.py
  mesh.py        NeuropilMesh — wraps one neuropil node; pump thread; MX props; dispatch
  chat.py        ChatBackend — rooms, history, local fan-out, mesh relay, de-dup
  main.py        FastAPI app (REST + WebSocket); lifespan; asyncio bridge; env config; serves frontend
frontend/        bundled web UI (vanilla HTML/CSS/JS, no build step; served at / + /assets)
vendor/neuropil/ vendored neuropil C library + python bindings (patched, see below)
scripts/
  build_neuropil.sh   cmake + ninja build libneuropil.so + CFFI _neuropil
  run.sh              set PYTHONPATH/LD_LIBRARY_PATH + exec uvicorn
tests/test_chat.py    pytest: unit + real two-node mesh + FastAPI REST/WS
examples/ws_client.py minimal WebSocket client
Containerfile         container image (single-stage)
README.md             user docs
AGENTS.md             this file
```

## Build / run / test

```bash
# system deps (once): cmake>=3.25, ninja, gcc, libsodium-dev, python3
./scripts/build_neuropil.sh          # build vendored neuropil + python binding
pip install -r requirements.txt      # app deps (fastapi, uvicorn, cffi)

./scripts/run.sh                     # uvicorn on 0.0.0.0:8000
# or container:
docker build -f Containerfile -t npchat .
docker run --rm -p 8000:8000 -p 4242:4242 npchat
```

**Always run the app/tests with the vendored neuropil on the path:**

```bash
export PYTHONPATH=$PWD:$PWD/vendor/neuropil/bindings/python_cffi
export LD_LIBRARY_PATH=$PWD/vendor/neuropil/build
```

`scripts/run.sh` does this for you.

### Tests

```bash
PYTHONPATH=$PWD:$PWD/vendor/neuropil/bindings/python_cffi \
LD_LIBRARY_PATH=$PWD/vendor/neuropil/build \
python3 -m pytest tests -q
```

Tests **require a working libsodium + built neuropil**. The cross-instance
mesh test needs local TCP on `127.0.0.1`. Expect ~45s total because neuropil
intent propagation takes a few seconds; don't shorten the waits.

## Conventions

- Keep `npchat/mesh.py` the only place that touches `neuropil.*`. Chat logic
  in `npchat/chat.py` stays transport-agnostic. FastAPI in `npchat/main.py`.
- **Threading:** neuropil calls receive callbacks from its own worker
  threads. Never touch asyncio/WebSocket objects from a mesh callback; use
  `loop.call_soon_threadsafe`. `ChatBackend` uses an `RLock`.
- **Dedup:** chat messages have a UUID `id`; `_deliver` drops ids already
  seen (handles local + mesh echo).
- **MX properties:** prosumer + ack destination + `intent_ttl` /
  `intent_update_after` / `max_retry`. Don't remove; intent propagation
  depends on it.
- Match existing style; keep changes minimal and consistent.

## neuropil specifics (hard-won)

1. Build neuropil **without `-DNDEBUG`** (default `Debug`). Upstream
   `__np_token_factory_derive` calls `np_cryptofactory_by_public/secret`
   inside `assert(...)`; under NDEBUG those calls vanish. The vendored copy
   **patches** those call sites to hoist the calls out of `assert`.
2. `NP_MX_*` roles: `NP_MX_PROSUMER` for chat (both send + receive).
3. Cross-instance delivery needs mesh + **intent propagation time**
   (~seconds); `np_has_receiver_for` only becomes true after intents
   exchange. Don't assert instantly.
4. `np_run(ctx, 0.01)` must be pumped repeatedly (we do it on a thread).
5. `np_listen(host, ...)` needs a real interface IP (`127.0.0.1`), not
   `0.0.0.0`, in some environments.
6. neuropil prints a harmless `cannot sign token without public key`
   ASSERT-noise line in places; it's non-fatal in this build.

### Vendored patches (vs upstream neuropil 1.1.0)

1. `CMakeLists.txt`: removed duplicate `add_executable(neuropil_identity …)`.
2. `src/np_keycache.c`: removed stray UTF-8 `U+00A0` in a `||`.
3. `src/np_token_factory.c`: hoisted `np_cryptofactory_*` out of `assert()`
   in `__np_token_factory_derive` (NDEBUG-safe).

When re-vendoring upstream, re-apply these.

## Container

`Containerfile` (single stage, `python:3.13-slim`): installs toolchain +
libsodium, `pip install`, `./scripts/build_neuropil.sh`, exposes `8000` +
`4242`, `ENTRYPOINT ["bash","/app/scripts/run.sh"]`. No network at runtime.

## Security notes

- This backend runs neuropil in **accept-all-peers** mode within its own
  trust domain (`set_*_cb(... -> true)`). Put it behind your own
  authN/authZ for untrusted clients; neuropil itself provides
  encryption/signing between mesh nodes.
- Never commit secrets/tokens. `.gitignore` excludes build artifacts + logs.
- If pushing, **do not push to `main`/`master`**; use a feature branch.

"""
npchat backend — FastAPI app wrapping a neuropil mesh.

Run with::

    uvicorn npchat.main:app --host 0.0.0.0 --port 8000

Configuration (environment variables):

    NP_HOST            interface for neuropil to listen on   (default 127.0.0.1)
    NP_PORT            neuropil port                         (default 4242)
    NP_PROTO           neuropil transport: tcp4 | udp4       (default tcp4)
    NP_BOOTSTRAP       connect string of a mesh bootstrap node (optional)
    NP_N_THREADS       neuropil worker threads               (default 4)
    NP_LOG_FILE        neuropil log file                     (optional)
    CHAT_HISTORY       per-room history length               (default 200)
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .chat import ChatBackend
from .mesh import NeuropilMesh

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("npchat.main")


# ---------------------------------------------------------------------
# wiring
# ---------------------------------------------------------------------
def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


class _State:
    mesh: Optional[NeuropilMesh] = None
    chat: Optional[ChatBackend] = None
    loop: Optional[asyncio.AbstractEventLoop] = None


state = _State()


def build_mesh() -> NeuropilMesh:
    return NeuropilMesh(
        port=_env_int("NP_PORT", 4242),
        host=os.environ.get("NP_HOST", "127.0.0.1"),
        proto=os.environ.get("NP_PROTO", "tcp4"),
        n_threads=_env_int("NP_N_THREADS", 4),
        log_file=os.environ.get("NP_LOG_FILE") or None,
        bootstrap=os.environ.get("NP_BOOTSTRAP") or None,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.loop = asyncio.get_running_loop()
    mesh = build_mesh().start()
    state.mesh = mesh
    state.chat = ChatBackend(mesh, history_limit=_env_int("CHAT_HISTORY", 200))
    state.chat.ensure_room("general")
    log.info(
        "npchat up: neuropil=%s addr=%s",
        mesh.fingerprint,
        mesh.address,
    )
    try:
        yield
    finally:
        mesh.stop()
        state.mesh = None
        state.chat = None


app = FastAPI(title="npchat", version="0.1.0", lifespan=lifespan)

# ---------------------------------------------------------------------
# bundled web frontend (static; no build step)
# ---------------------------------------------------------------------
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

if (FRONTEND_DIR / "assets").is_dir():
    app.mount(
        "/assets",
        StaticFiles(directory=FRONTEND_DIR / "assets"),
        name="assets",
    )


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    """Serve the chat web UI."""
    return FileResponse(FRONTEND_DIR / "index.html")


# ---------------------------------------------------------------------
# schemas
# ---------------------------------------------------------------------
class SendMessage(BaseModel):
    sender: str = "anonymous"
    text: str


# ---------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------
@app.get("/health")
async def health():
    return {"status": "ok", "neuropil_running": bool(state.mesh)}


@app.get("/identity")
async def identity():
    mesh = _require_mesh()
    return {
        "fingerprint": mesh.fingerprint,
        "address": mesh.address,
        "proto": mesh.proto,
        "port": mesh.port,
        "joined_mesh": mesh.joined,
        "route_count": mesh.route_count,
    }


@app.get("/rooms")
async def rooms():
    return {"rooms": _require_chat().list_rooms()}


@app.get("/rooms/{room}")
async def room_info(room: str):
    chat = _require_chat()
    chat.ensure_room(room)
    return {
        "room": room,
        "members": chat.room_members(room),
        "messages": len(chat.history(room)),
    }


@app.get("/rooms/{room}/messages")
async def room_messages(room: str, limit: Optional[int] = None):
    return {"room": room, "messages": _require_chat().history(room, limit)}


@app.post("/rooms/{room}/messages")
async def post_message(room: str, body: SendMessage):
    msg = _require_chat().send_message(room, body.sender, body.text)
    return msg


@app.post("/rooms/{room}/join")
async def join_room(room: str):
    chat = _require_chat()
    chat.ensure_room(room)
    return {"room": room, "joined": True}


# ---------------------------------------------------------------------
# WebSocket realtime API
# ---------------------------------------------------------------------
@app.websocket("/ws/{room}")
async def websocket_room(websocket: WebSocket, room: str, sender: str = "anonymous"):
    await websocket.accept()
    chat = _require_chat()
    room = chat.ensure_room(room)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def on_message(msg: dict) -> None:
        # called from a neuropil thread -> hop back onto the event loop
        loop.call_soon_threadsafe(queue.put_nowait, msg)

    chat.add_listener(room, on_message)
    try:
        # send recent history first
        for past in chat.history(room, 50):
            await websocket.send_json({"type": "history", "message": past})

        async def sender_to_clients() -> None:
            while True:
                msg = await queue.get()
                await websocket.send_json(msg)

        async def client_to_mesh() -> None:
            try:
                while True:
                    raw = await websocket.receive_text()
                    text, who = _parse_client_frame(raw, sender)
                    if text is not None:
                        chat.send_message(room, who, text)
            except WebSocketDisconnect:
                return  # normal client close; nothing to report

        sender_task = asyncio.create_task(sender_to_clients())
        receiver_task = asyncio.create_task(client_to_mesh())
        done, pending = await asyncio.wait(
            {sender_task, receiver_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # pragma: no cover
        log.debug("websocket closed: %s", exc)
    finally:
        chat.remove_listener(room, on_message)


def _parse_client_frame(raw: str, default_sender: str):
    """Accept either raw text or a JSON frame {"text":..., "sender":...}."""
    raw = raw.strip()
    if raw.startswith("{"):
        try:
            import json

            obj = json.loads(raw)
            text = obj.get("text")
            who = obj.get("sender", default_sender)
            if isinstance(text, str) and text:
                return text, (who or default_sender)
            return None, default_sender
        except Exception:
            return raw, default_sender
    if not raw:
        return None, default_sender
    return raw, default_sender


# ---------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------
def _require_mesh() -> NeuropilMesh:
    if state.mesh is None:
        raise RuntimeError("neuropil mesh not started")
    return state.mesh


def _require_chat() -> ChatBackend:
    if state.chat is None:
        raise RuntimeError("chat backend not started")
    return state.chat

"""End-to-end tests for the npchat backend."""

import json
import os
import sys
import threading
import time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

# ensure vendored neuropil binding is importable
NP_BINDINGS = os.path.join(HERE, "vendor", "neuropil", "bindings", "python_cffi")
sys.path.insert(0, NP_BINDINGS)

os.environ.setdefault("NP_PORT", "4599")

from npchat.chat import ChatBackend, _room_subject  # noqa: E402
from npchat.mesh import NeuropilMesh  # noqa: E402


# ---------------------------------------------------------------------
# pure logic
# ---------------------------------------------------------------------
def test_room_subject_sanitised():
    assert _room_subject("General") == "npchat.room.General"
    assert _room_subject("a b/c") == "npchat.room.a_b_c"
    assert _room_subject("") == "npchat.room.general"
    assert _room_subject("  ") == "npchat.room.general"


def test_local_delivery_dedup_and_history():
    # a mesh that never actually sends anything on the wire
    mesh = NeuropilMesh(port=4598, host="127.0.0.1", proto="tcp4", n_threads=1)
    try:
        chat = ChatBackend(mesh)
        got = []
        chat.add_listener("room", got.append)
        m = chat.send_message("room", "alice", "hi there")
        assert m["text"] == "hi there"
        assert m["sender"] == "alice"
        # delivered once locally
        assert [g["text"] for g in got] == ["hi there"]
        # a mesh echo of the same id must not duplicate
        chat._on_mesh_message("subj", json.dumps(m).encode())
        assert len(got) == 1
        # history recorded
        assert chat.history("room")[-1]["text"] == "hi there"
        assert chat.list_rooms() == ["room"]
    finally:
        mesh.stop()


def test_mesh_message_from_peer_is_fanned_out():
    mesh = NeuropilMesh(port=4597, host="127.0.0.1", proto="tcp4", n_threads=1)
    try:
        chat = ChatBackend(mesh)
        got = []
        chat.add_listener("room", got.append)
        peer_msg = {
            "type": "message",
            "id": "peer-1",
            "room": "room",
            "sender": "bob",
            "text": "from peer",
            "ts": time.time(),
        }
        chat._on_mesh_message("subj", json.dumps(peer_msg).encode())
        assert [g["text"] for g in got] == ["from peer"]
        assert chat.history("room")[-1]["sender"] == "bob"
    finally:
        mesh.stop()


# ---------------------------------------------------------------------
# real neuropil mesh: two backends exchange a room message
# ---------------------------------------------------------------------
def test_two_instances_exchange_message_over_neuropil():
    a = NeuropilMesh(port=4611, host="127.0.0.1", proto="tcp4", n_threads=4)
    b = NeuropilMesh(port=4612, host="127.0.0.1", proto="tcp4", n_threads=4)
    a.start()
    b.start()
    try:
        # connect B -> A
        b._node.join(a.address)
        chat_a = ChatBackend(a)
        chat_b = ChatBackend(b)

        received_b = []
        room = "lobby"
        chat_b.add_listener(room, received_b.append)
        chat_a.ensure_room(room)
        chat_b.ensure_room(room)

        # wait for mesh + intent propagation
        deadline = time.time() + 60
        while time.time() < deadline and not received_b:
            chat_a.send_message(room, "alice", "hello over neuropil")
            # note: local delivery on A only; B must receive via mesh
            time.sleep(1.0)
            # remove A-local echo noise; we only inspect B
        # filter to messages that arrived on B
        assert received_b, "B did not receive A's message over the neuropil mesh"
        assert any(m["text"] == "hello over neuropil" for m in received_b)
        assert any(m["sender"] == "alice" for m in received_b)
    finally:
        a.stop()
        b.stop()


# ---------------------------------------------------------------------
# FastAPI integration (REST + WebSocket) via TestClient
# ---------------------------------------------------------------------
def test_rest_and_websocket(monkeypatch):
    monkeypatch.setenv("NP_PORT", "4621")
    from fastapi.testclient import TestClient
    from npchat.main import app

    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        ident = client.get("/identity").json()
        assert ident["fingerprint"]
        assert ident["address"].split(":")[0] == ident["fingerprint"]
        assert "tcp4" in ident["address"] or "udp4" in ident["address"]

        # create + inspect room
        assert client.post("/rooms/general/join").json()["joined"] is True
        assert "general" in client.get("/rooms").json()["rooms"]

        # REST send
        r = client.post("/rooms/general/messages", json={"sender": "alice", "text": "hello rest"})
        assert r.status_code == 200
        assert r.json()["text"] == "hello rest"

        msgs = client.get("/rooms/general/messages").json()["messages"]
        assert any(m["text"] == "hello rest" for m in msgs)

        # WebSocket realtime
        with client.websocket_connect("/ws/general?sender=bob") as ws:
            ws.send_text(json.dumps({"sender": "bob", "text": "hi ws"}))
            # we should receive our own message back
            got = None
            for _ in range(5):
                frame = ws.receive_json()
                if frame.get("type") == "message" and frame.get("text") == "hi ws":
                    got = frame
                    break
            assert got is not None
            assert got["sender"] == "bob"
            assert got["room"] == "general"

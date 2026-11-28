"""
Chat domain logic on top of :class:`npchat.mesh.NeuropilMesh`.

* rooms            -> neuropil subjects ``npchat.room.<room>``
* local clients    -> in-process WebSocket subscribers (see ``main.py``)
* mesh relay       -> messages published on the room subject are received
                      from any neuropil peer and fanned out locally
* dedup            -> message ids ensure a message is delivered once
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set

from .mesh import NeuropilMesh

log = logging.getLogger("npchat.chat")

ROOM_SUBJECT_PREFIX = "npchat.room"

# A local listener receives a chat message dict.
LocalListener = Callable[[Dict], None]


def _room_subject(room: str) -> str:
    # sanitise room names for use in a neuropil subject
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in room.strip())
    return f"{ROOM_SUBJECT_PREFIX}.{safe or 'general'}"


@dataclass
class ChatMessage:
    id: str
    room: str
    sender: str
    text: str
    ts: float
    kind: str = "message"

    def to_dict(self) -> Dict:
        return {
            "type": self.kind,
            "id": self.id,
            "room": self.room,
            "sender": self.sender,
            "text": self.text,
            "ts": self.ts,
        }


class ChatBackend:
    def __init__(self, mesh: NeuropilMesh, history_limit: int = 200) -> None:
        self.mesh = mesh
        self.history_limit = history_limit
        self._lock = threading.RLock()
        self._history: Dict[str, List[Dict]] = {}
        self._listeners: Dict[str, Set[LocalListener]] = {}
        self._seen_ids: Set[str] = set()
        self._seen_order: List[str] = []
        self._subscribed_rooms: Set[str] = set()

    # -- rooms ----------------------------------------------------------
    def ensure_room(self, room: str) -> str:
        room = self._norm_room(room)
        with self._lock:
            if room not in self._subscribed_rooms:
                subject = _room_subject(room)
                self.mesh.subscribe(subject, self._on_mesh_message)
                self._subscribed_rooms.add(room)
                self._history.setdefault(room, [])
        return room

    @staticmethod
    def _norm_room(room: str) -> str:
        room = (room or "general").strip()
        return room or "general"

    def list_rooms(self) -> List[str]:
        with self._lock:
            rooms = set(self._subscribed_rooms) | set(self._history) | set(self._listeners)
        return sorted(rooms)

    # -- local listeners (WebSocket clients) ----------------------------
    def add_listener(self, room: str, listener: LocalListener) -> str:
        room = self.ensure_room(room)
        with self._lock:
            self._listeners.setdefault(room, set()).add(listener)
        return room

    def remove_listener(self, room: str, listener: LocalListener) -> None:
        room = self._norm_room(room)
        with self._lock:
            lst = self._listeners.get(room)
            if lst and listener in lst:
                lst.remove(listener)

    def room_members(self, room: str) -> int:
        room = self._norm_room(room)
        with self._lock:
            return len(self._listeners.get(room, set()))

    # -- messaging ------------------------------------------------------
    def send_message(self, room: str, sender: str, text: str) -> Dict:
        room = self.ensure_room(room)
        sender = (sender or "anonymous").strip() or "anonymous"
        msg = ChatMessage(
            id=uuid.uuid4().hex,
            room=room,
            sender=sender,
            text=text,
            ts=time.time(),
        ).to_dict()

        # publish onto the neuropil mesh (transport)
        payload = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        try:
            self.mesh.publish(_room_subject(room), payload)
        except Exception as exc:
            log.warning("mesh publish failed: %s", exc)

        # local delivery (reliable single-instance path); dedup vs mesh echo
        self._deliver(msg)
        return msg

    # -- incoming from neuropil mesh ------------------------------------
    def _on_mesh_message(self, subject_hex: str, payload: bytes) -> None:
        try:
            msg = json.loads(payload.decode("utf-8"))
        except Exception as exc:
            log.debug("non-chat mesh message: %s", exc)
            return
        if not isinstance(msg, dict) or msg.get("type") != "message":
            return
        room = self._norm_room(str(msg.get("room", "general")))
        msg["room"] = room
        self.ensure_room(room)
        self._deliver(msg)

    def _deliver(self, msg: Dict) -> None:
        mid = msg.get("id")
        with self._lock:
            if mid is not None:
                if mid in self._seen_ids:
                    return  # already delivered (local + mesh echo)
                self._remember_seen(mid)
            room = msg.get("room", "general")
            self._history.setdefault(room, []).append(msg)
            hist = self._history[room]
            if len(hist) > self.history_limit:
                del hist[0 : len(hist) - self.history_limit]
            listeners = list(self._listeners.get(room, set()))
        for listener in listeners:
            try:
                listener(msg)
            except Exception as exc:  # pragma: no cover
                log.exception("local listener failed: %s", exc)

    def _remember_seen(self, mid: str) -> None:
        self._seen_ids.add(mid)
        self._seen_order.append(mid)
        if len(self._seen_order) > 10000:
            old = self._seen_order.pop(0)
            self._seen_ids.discard(old)

    # -- history --------------------------------------------------------
    def history(self, room: str, limit: Optional[int] = None) -> List[Dict]:
        room = self._norm_room(room)
        with self._lock:
            hist = list(self._history.get(room, []))
        if limit is not None:
            hist = hist[-limit:]
        return hist

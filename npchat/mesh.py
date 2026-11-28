"""
Thin, thread-safe wrapper around a neuropil node.

A :class:`NeuropilMesh` owns one neuropil ``NeuropilNode`` and runs its
event loop on a dedicated background thread.  Subscribers register a
callback per chat *subject*; incoming messages are dispatched to them.

neuropil uses its own worker threads internally; we additionally pump
``np_run`` from one dedicated thread (the canonical pattern shown in
neuropil's own ``test_msg_delivery`` smoke test).
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Callable, Dict, List, Optional

# neuropil python bindings live in the vendored package.
from neuropil import NeuropilNode, neuropil, np_subject  # type: ignore

log = logging.getLogger("npchat.mesh")

MessageCallback = Callable[[str, bytes], None]  # (subject_hex, raw_payload)


def _subject_hex(name: str) -> str:
    """Map a human subject name to neuropil's 32-byte subject id (hex)."""
    return str(np_subject.generate(name.encode("utf-8")))


class NeuropilMesh:
    """One neuropil node + event-loop thread + per-subject dispatch."""

    def __init__(
        self,
        port: int,
        host: str = "127.0.0.1",
        proto: str = "tcp4",
        n_threads: int = 4,
        log_file: Optional[str] = None,
        log_level: int = logging.ERROR,
        bootstrap: Optional[str] = None,
    ) -> None:
        self.port = port
        self.host = host
        self.proto = proto
        self.bootstrap = bootstrap

        self._subjects: Dict[str, np_subject] = {}
        self._callbacks: Dict[str, List[MessageCallback]] = {}
        self._cb_lock = threading.RLock()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        settings = dict(n_threads=n_threads)
        if log_file:
            settings["log_file"] = os.fspath(log_file).encode("utf-8")
        settings["log_level"] = int(log_level)

        self._node = NeuropilNode(
            port=port,
            host=host.encode("utf-8"),
            proto=proto.encode("utf-8"),
            auto_run=False,
            **settings,
        )
        # A chat backend is its own trust domain: accept all peers.
        self._node.set_authenticate_cb(lambda s, t: True)
        self._node.set_authorize_cb(lambda s, t: True)
        self._node.set_accounting_cb(lambda s, t: True)
        self._node.run(0.0)

    # -- lifecycle ------------------------------------------------------
    def start(self) -> "NeuropilMesh":
        if self.bootstrap:
            try:
                self._node.join(self.bootstrap)
                log.info("joining mesh bootstrap %s", self.bootstrap)
            except Exception as exc:  # pragma: no cover - depends on network
                log.warning("could not join bootstrap %s: %s", self.bootstrap, exc)
        self._thread = threading.Thread(
            target=self._event_loop, name="neuropil-pump", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        try:
            self._node.shutdown(False)
        except Exception:  # pragma: no cover
            pass

    def _event_loop(self) -> None:
        # Canonical neuropil pattern: pump np_run repeatedly.
        while not self._stop.is_set():
            try:
                self._node.run(0.01)
            except Exception as exc:  # pragma: no cover
                log.debug("np_run error: %s", exc)

    # -- introspection --------------------------------------------------
    @property
    def address(self) -> str:
        try:
            return self._node.get_address()
        except Exception:
            return ""

    @property
    def fingerprint(self) -> str:
        try:
            return str(self._node.get_fingerprint())
        except Exception:
            return ""

    @property
    def joined(self) -> bool:
        try:
            return bool(self._node.has_joined())
        except Exception:
            return False

    @property
    def route_count(self) -> int:
        try:
            return int(self._node.get_route_count())
        except Exception:
            return 0

    # -- subjects -------------------------------------------------------
    def _get_subject(self, name: str) -> np_subject:
        key = name
        subj = self._subjects.get(key)
        if subj is None:
            subj = np_subject.generate(name.encode("utf-8"))
            self._subjects[key] = subj
        return subj

    def subject_hex(self, name: str) -> str:
        return str(self._get_subject(name))

    # -- pub/sub --------------------------------------------------------
    def subscribe(self, subject_name: str, callback: MessageCallback) -> str:
        """Register *callback* for messages on *subject_name*.

        Returns the neuropil subject id (hex).  Idempotent per subject.
        """
        subject = self._get_subject(subject_name)
        hexid = str(subject)
        with self._cb_lock:
            first = hexid not in self._callbacks
            self._callbacks.setdefault(hexid, []).append(callback)
        if first:
            self._node.set_receive_cb(subject, self._dispatch)
            self._configure_mx(subject)
        return hexid

    def unsubscribe(self, subject_name: str, callback: MessageCallback) -> None:
        hexid = self.subject_hex(subject_name)
        with self._cb_lock:
            cbs = self._callbacks.get(hexid)
            if cbs and callback in cbs:
                cbs.remove(callback)

    def publish(self, subject_name: str, payload: bytes) -> None:
        subject = self._get_subject(subject_name)
        # make sure we are configured as a producer on this subject too
        if str(subject) not in self._callbacks:
            self._configure_mx(subject)
        self._node.send(subject, payload)

    def _configure_mx(self, subject: np_subject) -> None:
        try:
            mxp = self._node.get_mx_properties(subject)
            mxp.role = neuropil.NP_MX_PROSUMER
            mxp.ackmode = neuropil.NP_MX_ACK_DESTINATION
            mxp.intent_ttl = 300
            mxp.intent_update_after = 20
            mxp.max_retry = 3
            mxp.apply()
        except Exception as exc:
            log.debug("could not set mx properties: %s", exc)

    def _dispatch(self, msg) -> bool:  # noqa: ANN001 - neuropil np_message
        try:
            subject_hex = str(msg.subject)
            payload = msg.raw()
        except Exception as exc:  # pragma: no cover
            log.debug("bad message: %s", exc)
            return True
        with self._cb_lock:
            cbs = list(self._callbacks.get(subject_hex, []))
        for cb in cbs:
            try:
                cb(subject_hex, payload)
            except Exception as exc:  # pragma: no cover
                log.exception("subscriber callback failed: %s", exc)
        return True

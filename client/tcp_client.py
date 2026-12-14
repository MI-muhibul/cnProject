"""Core raw TCP socket client with generation-safe reconnects and live telemetry."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import socket
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

from shared.config import FILE_CHUNK_SIZE, MAX_FILE_SIZE
from shared.protocol import MsgType, ProtocolError, hms_time_str, recv_frame, send_frame


class TCPClient:
    """Thread-safe raw TCP client communicating over length-prefixed JSON frames."""

    def __init__(self, on_event: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self.on_event = on_event
        self._sock: socket.socket | None = None
        self._recv_thread: threading.Thread | None = None
        self._send_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._state_lock = threading.Lock()

        self._conn_gen = 0
        self.connected = False
        self.nickname = ""
        self.role = "user"
        self.avatar_color = "#0084FF"
        self.local_addr: tuple[str, int] | None = None
        self.remote_addr: tuple[str, int] | None = None

        self._bytes_sent = 0
        self._bytes_recv = 0
        self._frames_sent = 0
        self._frames_recv = 0
        self._last_rtt_ms: float | None = None
        self._frame_logs: deque[dict[str, Any]] = deque(maxlen=60)
        self._disconnect_notified = False
        self._manual_disconnect = False
        self.last_auth_error_code = ""
        self._upload_lock = threading.Lock()
        self._upload_waiters: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self._download_lock = threading.Lock()
        self._active_downloads: dict[str, dict[str, Any]] = {}

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.on_event is not None:
            self.on_event(event_type, payload)

    def _record_tx(self, msg_type: str, wire_bytes: int) -> None:
        entry = {
            "dir": "TX",
            "type": msg_type,
            "bytes": wire_bytes,
            "time": hms_time_str(),
        }
        with self._stats_lock:
            self._bytes_sent += wire_bytes
            self._frames_sent += 1
            self._frame_logs.append(entry)

    def _record_rx(self, msg_type: str, wire_bytes: int) -> None:
        entry = {
            "dir": "RX",
            "type": msg_type,
            "bytes": wire_bytes,
            "time": hms_time_str(),
        }
        with self._stats_lock:
            self._bytes_recv += wire_bytes
            self._frames_recv += 1
            self._frame_logs.append(entry)

    def get_stats(self) -> dict[str, Any]:
        """Return a snapshot of live TCP socket metrics and recent frame logs."""
        with self._stats_lock:
            return {
                "connected": self.connected,
                "local_addr": self.local_addr,
                "remote_addr": self.remote_addr,
                "bytes_sent": self._bytes_sent,
                "bytes_recv": self._bytes_recv,
                "frames_sent": self._frames_sent,
                "frames_recv": self._frames_recv,
                "last_rtt_ms": self._last_rtt_ms,
                "frame_logs": list(self._frame_logs),
            }

    def connect(
        self,
        host: str,
        port: int,
        nickname: str,
        avatar_color: str = "#0084FF",
        is_admin: bool = False,
        password: str = "",
        timeout: float = 8.0,
        since: int | None = None,
        resume_token: str | None = None,
        client_ip: str | None = None,
    ) -> tuple[bool, dict[str, Any] | str]:
        """Establish a raw TCP connection and perform the AUTH handshake."""
        self.disconnect(silent=True)

        with self._stats_lock:
            self._bytes_sent = 0
            self._bytes_recv = 0
            self._frames_sent = 0
            self._frames_recv = 0
            self._last_rtt_ms = None
            self._frame_logs.clear()

        self._disconnect_notified = False
        self._manual_disconnect = False
        self.last_auth_error_code = ""
        self._upload_lock = threading.Lock()
        self._upload_waiters: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self._download_lock = threading.Lock()
        self._active_downloads: dict[str, dict[str, Any]] = {}

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect((host, int(port)))
            auth_payload: dict[str, Any] = {
                "nickname": nickname.strip(),
                "avatar_color": avatar_color,
                "is_admin": bool(is_admin),
                "password": password,
            }
            if since is not None:
                auth_payload["since"] = int(since)
            if resume_token:
                auth_payload["resume_token"] = resume_token
            if client_ip:
                auth_payload["client_ip"] = client_ip

            sent_bytes = send_frame(sock, MsgType.AUTH, auth_payload)
            self._record_tx(MsgType.AUTH, sent_bytes)

            resp, recv_bytes = recv_frame(sock)
            if resp is None:
                sock.close()
                return False, "Server closed connection during authentication."
            self._record_rx(resp["type"], recv_bytes)

            if resp["type"] == MsgType.AUTH_ERROR:
                self.last_auth_error_code = str(resp["payload"].get("code", ""))
                sock.close()
                return False, str(resp["payload"].get("message", "Authentication failed."))

            if resp["type"] != MsgType.AUTH_OK:
                sock.close()
                return False, f"Unexpected handshake response: {resp['type']}"

            sock.settimeout(None)
            ok_payload = resp["payload"]
            with self._state_lock:
                self._conn_gen += 1
                gen = self._conn_gen
                self._sock = sock
                self.connected = True
                self.nickname = ok_payload["nickname"]
                self.role = ok_payload.get("role", "user")
                self.avatar_color = ok_payload.get("avatar_color", avatar_color)
                try:
                    self.local_addr = sock.getsockname()
                    self.remote_addr = sock.getpeername()
                except OSError:
                    self.local_addr = None
                    self.remote_addr = (host, int(port))

            self._recv_thread = threading.Thread(
                target=self._recv_loop,
                args=(sock, gen),
                name=f"TCPRecv-{self.nickname}-{gen}",
                daemon=True,
            )
            self._recv_thread.start()
            return True, ok_payload

        except (OSError, ProtocolError, ValueError) as exc:
            try:
                sock.close()
            except OSError:
                pass
            return False, f"Connection failed: {exc}"

    def _recv_loop(self, sock: socket.socket, gen: int) -> None:
        disconnect_reason = "Connection closed by server."
        while True:
            with self._state_lock:
                if gen != self._conn_gen or self._sock is not sock or not self.connected:
                    return
            try:
                frame, wire_bytes = recv_frame(sock)
                if frame is None:
                    break
                mtype = frame["type"]
                payload = frame["payload"]
                self._record_rx(mtype, wire_bytes)

                if mtype == MsgType.PONG:
                    sent_at = payload.get("sent_at")
                    if isinstance(sent_at, (int, float)):
                        rtt = (time.perf_counter() - float(sent_at)) * 1000.0
                        if 0.0 <= rtt <= 60000.0:
                            rounded = round(rtt, 2)
                            with self._stats_lock:
                                self._last_rtt_ms = rounded
                            payload = {**payload, "rtt_ms": rounded}
                        else:
                            payload = {k: v for k, v in payload.items() if k != "rtt_ms"}

                if mtype == MsgType.FILE_PROGRESS:
                    uid = str(payload.get("upload_id", ""))
                    with self._upload_lock:
                        waiter = self._upload_waiters.get(uid)
                    if waiter is not None:
                        ev, box = waiter
                        box["payload"] = payload
                        ev.set()

                if mtype == MsgType.ERROR and payload.get("upload_id"):
                    uid = str(payload.get("upload_id", ""))
                    with self._upload_lock:
                        waiter = self._upload_waiters.get(uid)
                    if waiter is not None:
                        ev, box = waiter
                        box["error"] = str(payload.get("message", "Upload failed."))
                        ev.set()

                if (
                    mtype in (MsgType.FILE_BEGIN, MsgType.FILE_CHUNK, MsgType.FILE_END)
                    and payload.get("direction") == "download"
                ):
                    self._handle_download_frame(mtype, payload)
                    continue

                self._emit(mtype, payload)

                if mtype in (MsgType.KICKED, MsgType.BANNED):
                    disconnect_reason = str(payload.get("reason", mtype))
                    break
            except (ConnectionError, OSError, ProtocolError) as exc:
                if not self._manual_disconnect:
                    disconnect_reason = str(exc) or "Connection lost."
                break

        is_current = self._cleanup_socket(expected_gen=gen)
        if is_current and not self._manual_disconnect and not self._disconnect_notified:
            self._disconnect_notified = True
            self._emit("DISCONNECTED", {"reason": disconnect_reason})

    def _wake_pending_transfers(self, reason: str = "Connection lost.") -> None:
        with self._upload_lock:
            waiters = list(self._upload_waiters.values())
            self._upload_waiters.clear()
        for ev, box in waiters:
            box.setdefault("error", reason)
            ev.set()
        with self._download_lock:
            dls = list(self._active_downloads.items())
        for fid, dl in dls:
            if not dl.get("legacy"):
                self._finish_disk_download(fid, dl, False, reason)
            else:
                with self._download_lock:
                    self._active_downloads.pop(fid, None)

    def _cleanup_socket(self, expected_gen: int | None = None) -> bool:
        with self._state_lock:
            if expected_gen is not None and expected_gen != self._conn_gen:
                return False
            self.connected = False
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._wake_pending_transfers("Connection lost.")
        return True

    def disconnect(self, silent: bool = False) -> None:
        """Close the active TCP socket connection."""
        self._manual_disconnect = True
        if silent:
            self._disconnect_notified = True
        with self._state_lock:
            self._conn_gen += 1
        self._cleanup_socket()

    def send(self, msg_type: str, payload: dict[str, Any] | None = None) -> bool:
        """Thread-safely send one framed message to the server."""
        with self._send_lock:
            sock = self._sock
            if sock is None or not self.connected:
                return False
            try:
                wire_bytes = send_frame(sock, msg_type, payload)
                self._record_tx(msg_type, wire_bytes)
                return True
            except (OSError, ProtocolError):
                return False

    # ------------------------------------------------------------------
    # High-level chat & moderation helpers
    # ------------------------------------------------------------------

    def send_room_message(
        self,
        room: str,
        text: str,
        client_id: str | None = None,
        reply_to: dict[str, Any] | None = None,
    ) -> bool:
        payload: dict[str, Any] = {"room": room, "text": text}
        if client_id:
            payload["client_id"] = client_id
        if reply_to:
            payload["reply_to"] = reply_to
        return self.send(MsgType.ROOM_MSG, payload)

    def send_dm(
        self,
        to: str,
        text: str,
        client_id: str | None = None,
        reply_to: dict[str, Any] | None = None,
    ) -> bool:
        payload: dict[str, Any] = {"to": to, "text": text}
        if client_id:
            payload["client_id"] = client_id
        if reply_to:
            payload["reply_to"] = reply_to
        return self.send(MsgType.DM_MSG, payload)

    def _handle_download_frame(self, mtype: str, payload: dict[str, Any]) -> None:
        fid = str(payload.get("file_id", ""))
        if not fid:
            return
        with self._download_lock:
            dl = self._active_downloads.get(fid)
            if dl is None and mtype == MsgType.FILE_BEGIN:
                dl = {
                    "legacy": True,
                    "chunks": bytearray(),
                    "filename": str(payload.get("filename", "attachment")),
                    "mime_type": str(payload.get("mime_type", "application/octet-stream")),
                    "file_size": int(payload.get("file_size", 0)),
                }
                self._active_downloads[fid] = dl

        if dl is None:
            return

        if dl.get("legacy"):
            if mtype == MsgType.FILE_CHUNK:
                dl["chunks"].extend(
                    base64.b64decode(str(payload.get("data_b64", "")).encode("ascii"))
                )
            elif mtype == MsgType.FILE_END:
                with self._download_lock:
                    self._active_downloads.pop(fid, None)
                raw = bytes(dl["chunks"])
                self._emit(
                    MsgType.FILE_DATA,
                    {
                        "file_id": fid,
                        "filename": dl["filename"],
                        "mime_type": dl["mime_type"],
                        "file_size": len(raw),
                        "data_b64": base64.b64encode(raw).decode("ascii"),
                    },
                )
            return

        cancel_ev = dl.get("cancel_event")
        if cancel_ev is not None and cancel_ev.is_set():
            self._finish_disk_download(fid, dl, False, "Download cancelled.")
            return

        if mtype == MsgType.FILE_BEGIN:
            try:
                dl["fh"] = Path(dl["dest_path"]).open("wb")
                dl["hasher"] = hashlib.sha256()
                dl["file_size"] = int(payload.get("file_size", 0))
                dl["received"] = 0
                dl["started_at"] = time.monotonic()
            except OSError as exc:
                self._finish_disk_download(fid, dl, False, str(exc))
        elif mtype == MsgType.FILE_CHUNK:
            fh = dl.get("fh")
            if fh is None:
                return
            try:
                chunk = base64.b64decode(str(payload.get("data_b64", "")).encode("ascii"))
                fh.write(chunk)
                dl["hasher"].update(chunk)
                dl["received"] += len(chunk)
                cb = dl.get("on_progress")
                if cb is not None and dl["file_size"] > 0:
                    elapsed = max(0.05, time.monotonic() - dl["started_at"])
                    cb(dl["received"], dl["file_size"], dl["received"] / elapsed)
            except Exception as exc:
                self._finish_disk_download(fid, dl, False, str(exc))
        elif mtype == MsgType.FILE_END:
            fh = dl.get("fh")
            if fh is not None:
                try:
                    fh.flush()
                    fh.close()
                except OSError:
                    pass
                dl["fh"] = None
            expected_sha = str(payload.get("sha256", "")).lower()
            actual_sha = dl["hasher"].hexdigest() if dl.get("hasher") else ""
            if expected_sha and actual_sha and expected_sha != actual_sha:
                self._finish_disk_download(fid, dl, False, "SHA-256 mismatch.")
            else:
                self._finish_disk_download(fid, dl, True, "")

    def _finish_disk_download(
        self, fid: str, dl: dict[str, Any], ok: bool, err: str
    ) -> None:
        with self._download_lock:
            self._active_downloads.pop(fid, None)
        fh = dl.get("fh")
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        if not ok:
            try:
                p = Path(dl["dest_path"])
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        dl["ok"] = ok
        dl["error"] = err
        dl["done_event"].set()

    def send_file(
        self,
        target_type: str,
        target: str,
        file_path: str | Path,
        caption: str = "",
        client_id: str | None = None,
    ) -> tuple[bool, str]:
        return self.send_file_chunked(
            target_type=target_type,
            target=target,
            file_path=file_path,
            caption=caption,
            client_id=client_id,
        )

    def send_file_chunked(
        self,
        target_type: str,
        target: str,
        file_path: str | Path,
        caption: str = "",
        client_id: str | None = None,
        on_progress: Callable[[int, int, float], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[bool, str]:
        path = Path(file_path)
        if not path.is_file():
            return False, "File does not exist."
        file_size = path.stat().st_size
        if file_size <= 0:
            return False, "Cannot send an empty file."
        if file_size > MAX_FILE_SIZE:
            return False, f"File exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB limit."

        mime_type, _ = mimetypes.guess_type(path.name)
        upload_id = uuid.uuid4().hex[:16]

        def _wait_event(
            ev: threading.Event, timeout: float
        ) -> tuple[bool, bool]:
            """Wait for ev with cancel polling. Returns (signaled, cancelled)."""
            deadline = time.monotonic() + timeout
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return False, True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, False
                if ev.wait(timeout=min(0.1, remaining)):
                    return True, False

        ev = threading.Event()
        box: dict[str, Any] = {}
        with self._upload_lock:
            self._upload_waiters[upload_id] = (ev, box)
        begin_payload: dict[str, Any] = {
            "upload_id": upload_id,
            "target_type": target_type,
            "target": target,
            "filename": path.name,
            "size": file_size,
            "mime_type": mime_type or "application/octet-stream",
            "caption": caption,
        }
        if client_id:
            begin_payload["client_id"] = client_id
        if not self.send(MsgType.FILE_BEGIN, begin_payload):
            with self._upload_lock:
                self._upload_waiters.pop(upload_id, None)
            return False, "Failed to start upload."
        signaled, cancelled = _wait_event(ev, 15.0)
        with self._upload_lock:
            self._upload_waiters.pop(upload_id, None)
        if cancelled:
            self.send(MsgType.FILE_ABORT, {"upload_id": upload_id})
            return False, "Upload cancelled."
        if not signaled:
            return False, "Upload handshake timed out."
        if "error" in box:
            return False, str(box["error"])

        hasher = hashlib.sha256()
        sent_bytes = 0
        index = 0
        started_at = time.monotonic()
        try:
            with path.open("rb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        self.send(MsgType.FILE_ABORT, {"upload_id": upload_id})
                        return False, "Upload cancelled."
                    chunk = fh.read(FILE_CHUNK_SIZE)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    ev = threading.Event()
                    box = {}
                    with self._upload_lock:
                        self._upload_waiters[upload_id] = (ev, box)
                    ok = self.send(
                        MsgType.FILE_CHUNK,
                        {
                            "upload_id": upload_id,
                            "index": index,
                            "data_b64": base64.b64encode(chunk).decode("ascii"),
                        },
                    )
                    if not ok:
                        with self._upload_lock:
                            self._upload_waiters.pop(upload_id, None)
                        return False, "Connection lost during upload."
                    signaled, cancelled = _wait_event(ev, 15.0)
                    with self._upload_lock:
                        self._upload_waiters.pop(upload_id, None)
                    if cancelled:
                        self.send(MsgType.FILE_ABORT, {"upload_id": upload_id})
                        return False, "Upload cancelled."
                    if not signaled:
                        return False, "Chunk ACK timed out."
                    if "error" in box:
                        return False, str(box["error"])
                    sent_bytes += len(chunk)
                    index += 1
                    if on_progress is not None:
                        elapsed = max(0.05, time.monotonic() - started_at)
                        on_progress(sent_bytes, file_size, sent_bytes / elapsed)
        except OSError as exc:
            self.send(MsgType.FILE_ABORT, {"upload_id": upload_id})
            return False, str(exc)

        if cancel_event is not None and cancel_event.is_set():
            self.send(MsgType.FILE_ABORT, {"upload_id": upload_id})
            return False, "Upload cancelled."

        ev = threading.Event()
        box = {}
        with self._upload_lock:
            self._upload_waiters[upload_id] = (ev, box)
        if not self.send(
            MsgType.FILE_END,
            {"upload_id": upload_id, "sha256": hasher.hexdigest()},
        ):
            with self._upload_lock:
                self._upload_waiters.pop(upload_id, None)
            return False, "Failed to send FILE_END."
        signaled, cancelled = _wait_event(ev, 30.0)
        with self._upload_lock:
            self._upload_waiters.pop(upload_id, None)
        if cancelled:
            self.send(MsgType.FILE_ABORT, {"upload_id": upload_id})
            return False, "Upload cancelled."
        if not signaled:
            return False, "Upload finalization timed out."
        if "error" in box:
            return False, str(box["error"])
        return True, ""

    def download_file(
        self,
        file_id: str,
        dest_path: str | Path,
        on_progress: Callable[[int, int, float], None] | None = None,
        cancel_event: threading.Event | None = None,
        timeout: float = 120.0,
    ) -> tuple[bool, str]:
        done_ev = threading.Event()
        dl: dict[str, Any] = {
            "legacy": False,
            "dest_path": Path(dest_path),
            "on_progress": on_progress,
            "cancel_event": cancel_event,
            "done_event": done_ev,
            "ok": False,
            "error": "Download timed out.",
        }
        with self._download_lock:
            self._active_downloads[file_id] = dl
        if not self.request_file(file_id):
            with self._download_lock:
                self._active_downloads.pop(file_id, None)
            return False, "Not connected."
        deadline = time.monotonic() + timeout
        while not done_ev.wait(timeout=0.1):
            if cancel_event is not None and cancel_event.is_set():
                self._finish_disk_download(file_id, dl, False, "Download cancelled.")
                return False, "Download cancelled."
            if time.monotonic() >= deadline:
                self._finish_disk_download(file_id, dl, False, "Download timed out.")
                return False, "Download timed out."
        return bool(dl.get("ok")), str(dl.get("error", ""))

    def send_file_bytes(
        self,
        target_type: str,
        target: str,
        filename: str,
        raw_bytes: bytes,
        mime_type: str = "application/octet-stream",
        caption: str = "",
        client_id: str | None = None,
    ) -> tuple[bool, str]:
        if len(raw_bytes) == 0:
            return False, "Cannot send an empty file."
        if len(raw_bytes) > MAX_FILE_SIZE:
            return False, f"File exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB limit."
        encoded = base64.b64encode(raw_bytes).decode("ascii")
        payload: dict[str, Any] = {
            "target_type": target_type,
            "target": target,
            "filename": filename,
            "file_size": len(raw_bytes),
            "mime_type": mime_type,
            "data_b64": encoded,
            "caption": caption,
        }
        if client_id:
            payload["client_id"] = client_id
        ok = self.send(MsgType.FILE_MSG, payload)
        return ok, "" if ok else "Failed to send file over TCP socket."

    def request_file(self, file_id: str) -> bool:
        return self.send(MsgType.FILE_GET, {"file_id": file_id})

    def request_history(
        self,
        target_type: str,
        target: str,
        before_ts: int | None = None,
        limit: int = 30,
    ) -> bool:
        payload: dict[str, Any] = {
            "target_type": target_type,
            "target": target,
            "limit": limit,
        }
        if before_ts is not None:
            payload["before_ts"] = before_ts
        return self.send(MsgType.HISTORY_GET, payload)

    def send_typing(self, target_type: str, target: str, is_typing: bool) -> bool:
        return self.send(
            MsgType.TYPING,
            {"target_type": target_type, "target": target, "is_typing": bool(is_typing)},
        )

    def send_reaction(self, msg_id: str, emoji: str) -> bool:
        return self.send(MsgType.REACT, {"msg_id": msg_id, "emoji": emoji})

    def create_room(self, room: str) -> bool:
        return self.send(MsgType.CREATE_ROOM, {"room": room})

    def join_room(self, room: str) -> bool:
        return self.send(MsgType.JOIN_ROOM, {"room": room})

    def send_ping(self) -> bool:
        return self.send(MsgType.PING, {"sent_at": time.perf_counter()})

    def admin_kick(self, target: str, reason: str = "") -> bool:
        return self.send(
            MsgType.ADMIN_CMD, {"action": "kick", "target": target, "reason": reason}
        )

    def admin_ban(self, target: str, reason: str = "") -> bool:
        return self.send(
            MsgType.ADMIN_CMD, {"action": "ban", "target": target, "reason": reason}
        )

    def admin_unban(self, target: str) -> bool:
        return self.send(MsgType.ADMIN_CMD, {"action": "unban", "target": target})

    def admin_announce(self, text: str) -> bool:
        return self.send(MsgType.ADMIN_CMD, {"action": "announce", "text": text})

    def admin_list_bans(self) -> bool:
        return self.send(MsgType.ADMIN_CMD, {"action": "list_bans"})

    def admin_list_audit(self) -> bool:
        return self.send(MsgType.ADMIN_CMD, {"action": "list_audit"})

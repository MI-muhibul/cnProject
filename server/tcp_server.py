"""Multi-threaded raw TCP chat server with SQLite persistence, rate limiting & slow-consumer isolation."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import logging
import re
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Callable

from PIL import Image

from server.ban_manager import BanManager
from server.client_session import ClientSession, enable_tcp_keepalive
from server.storage import ChatStorage, canonical_dm_key
from shared.config import (
    ADMIN_ONLY_NICKNAMES,
    AUTH_FAIL_MAX_ATTEMPTS,
    AUTH_FAIL_WINDOW_SEC,
    AVATAR_COLORS,
    BANS_FILE,
    DB_FILE,
    DEFAULT_BIND_HOST,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PORT,
    DEFAULT_ROOMS,
    FILE_CHUNK_SIZE,
    MAX_AUTH_HISTORY_BYTES,
    MAX_CONCURRENT_UPLOADS_PER_USER,
    MAX_FILE_SIZE,
    MAX_HISTORY_PER_ROOM,
    MAX_MESSAGE_LENGTH,
    MAX_NICKNAME_LENGTH,
    MAX_ROOM_NAME_LENGTH,
    MAX_ROOMS,
    MAX_THUMBNAIL_BYTES,
    NICK_CLAIM_TTL_DAYS,
    RESERVED_NICKNAMES,
    TRUSTED_GATEWAYS,
    UPLOAD_IDLE_TIMEOUT_SEC,
    UPLOADS_DIR,
)
from shared.protocol import (
    MsgType,
    ProtocolError,
    encode_frame,
    hms_time_str,
    local_time_str,
    recv_frame,
    send_frame,
    utc_iso_now,
    utc_now_ms,
)

NAME_PATTERN = re.compile(r"^[A-Za-z0-9 _\-]+$")


@dataclass
class _ActiveUpload:
    upload_id: str
    owner_key: str
    target_type: str
    target: str
    filename: str
    expected_size: int
    mime_type: str
    caption: str
    client_id: str
    tmp_path: Path
    fh: BinaryIO
    hasher: Any
    received_bytes: int = 0
    next_index: int = 0
    last_activity: float = 0.0


class TCPChatServer:
    """Raw AF_INET/SOCK_STREAM multi-client chat server with rooms, DMs, files & moderation."""

    def __init__(
        self,
        host: str = DEFAULT_BIND_HOST,
        port: int = DEFAULT_PORT,
        admin_password: str = "",
        bans_file: Path | str = BANS_FILE,
        db_file: Path | str = DB_FILE,
        uploads_dir: Path | str = UPLOADS_DIR,
        persist: bool = True,
        check_ip_bans: bool = False,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
        upload_idle_timeout: float = UPLOAD_IDLE_TIMEOUT_SEC,
        nick_claim_ttl_days: int = NICK_CLAIM_TTL_DAYS,
        trusted_gateways: set[str] | None = None,
        log_callback: Callable[[str], None] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.admin_password = admin_password
        self.check_ip_bans = check_ip_bans
        self.idle_timeout = float(idle_timeout)
        self.upload_idle_timeout = float(upload_idle_timeout)
        self.nick_claim_ttl_days = int(nick_claim_ttl_days)
        self.trusted_gateways = (
            set(trusted_gateways) if trusted_gateways is not None else set(TRUSTED_GATEWAYS)
        )
        self.ban_manager = BanManager(bans_file)
        self.storage = ChatStorage(
            db_path=db_file, uploads_dir=uploads_dir, persist=persist
        )
        self.storage.ensure_default_rooms(DEFAULT_ROOMS)
        self._log_callback = log_callback
        self._logger = logger or logging.getLogger("tcp_messenger.server")

        self._lock = threading.RLock()
        self._running = False
        self._server_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._watchdog_thread: threading.Thread | None = None

        self.clients: dict[str, ClientSession] = {}
        self.rooms: list[str] = self.storage.list_rooms()
        self._auth_failures: dict[tuple[str, str], list[float]] = {}
        self._recent_departures: dict[str, float] = {}
        self._uploads_lock = threading.Lock()
        self._active_uploads: dict[str, _ActiveUpload] = {}

    def log(self, message: str, level: int = logging.INFO) -> None:
        """Emit a timestamped structured log line."""
        line = f"[{hms_time_str()}] {message}"
        if self._log_callback:
            self._log_callback(line)
        else:
            self._logger.log(level, message)

    def start(self, blocking: bool = True) -> None:
        """Bind, listen, and begin accepting incoming TCP client connections."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.port))
        sock.listen(64)
        sock.settimeout(1.0)

        self._server_sock = sock
        self.port = sock.getsockname()[1]
        self._running = True
        self.log(f"TCPChatServer listening on {self.host}:{self.port}")

        self._watchdog_thread = threading.Thread(
            target=self._idle_watchdog_loop, name="IdleWatchdog", daemon=True
        )
        self._watchdog_thread.start()

        if blocking:
            self._accept_loop()
        else:
            self._accept_thread = threading.Thread(
                target=self._accept_loop, name="TCPAcceptLoop", daemon=True
            )
            self._accept_thread.start()

    def stop(self) -> None:
        """Gracefully stop the server and disconnect all active clients."""
        self._running = False
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None

        with self._lock:
            sessions = list(self.clients.values())
            self.clients.clear()

        for session in sessions:
            session.close()
        with self._uploads_lock:
            remaining = list(self._active_uploads.values())
            self._active_uploads.clear()
        for up in remaining:
            self._abort_upload_entry(up)
        self.storage.close()
        self.log("TCPChatServer stopped.")

    def _accept_loop(self) -> None:
        while self._running and self._server_sock:
            try:
                conn, addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            worker = threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                name=f"Client-{addr[0]}:{addr[1]}",
                daemon=True,
            )
            worker.start()

    def _idle_watchdog_loop(self) -> None:
        base = self.idle_timeout if self.idle_timeout > 0 else self.upload_idle_timeout
        interval = max(0.2, min(2.0, base / 4.0)) if base > 0 else 1.0
        while self._running:
            time.sleep(interval)
            if not self._running:
                continue
            if self.idle_timeout > 0:
                now = time.monotonic()
                stale: list[ClientSession] = []
                with self._lock:
                    for sess in self.clients.values():
                        if now - sess.last_activity > self.idle_timeout:
                            stale.append(sess)
                for sess in stale:
                    self.log(f"IDLE TIMEOUT: disconnecting {sess.nickname}", level=logging.WARNING)
                    sess.close()
            self._cleanup_idle_uploads()

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        session: ClientSession | None = None
        try:
            enable_tcp_keepalive(conn)
            conn.settimeout(15.0)
            frame, _ = recv_frame(conn)
            conn.settimeout(None)

            if frame is None or frame.get("type") != MsgType.AUTH:
                self._send_auth_error(conn, "AUTH_REQUIRED", "First frame must be AUTH")
                return

            auth_res = self._authenticate(conn, addr, frame["payload"])
            if auth_res is None:
                return
            session, took_over = auth_res

            self.log(
                f"CONNECTED: {session.nickname} ({session.role}) from {addr[0]}:{addr[1]}"
            )
            self._broadcast_presence()
            with self._lock:
                last_left = self._recent_departures.pop(session.nickname.lower(), None)
            recent_reconnect = (
                last_left is not None and (time.monotonic() - last_left) < 30.0
            )
            if not took_over and not recent_reconnect:
                self._broadcast_system(
                    f"{session.nickname} joined the chat", room="General"
                )

            while self._running and not session._closed:
                msg, _ = recv_frame(conn)
                if msg is None:
                    break
                session.touch()

                mtype = msg.get("type")
                if (
                    mtype
                    not in (
                        MsgType.PING,
                        MsgType.TYPING,
                        MsgType.FILE_CHUNK,
                        MsgType.FILE_END,
                        MsgType.FILE_ABORT,
                    )
                    and not session.allow_frame()
                ):
                    session.send(
                        MsgType.ERROR,
                        {"message": "Rate limit exceeded. Please slow down."},
                    )
                    continue

                try:
                    self._dispatch_message(session, msg)
                except Exception as exc:
                    self.log(
                        f"DISPATCH ERROR ({session.nickname}): {exc}",
                        level=logging.WARNING,
                    )
                    session.send(
                        MsgType.ERROR,
                        {"message": "Invalid request payload."},
                    )

        except (ConnectionError, OSError, ProtocolError):
            pass
        finally:
            if session is not None:
                self._cleanup_session_uploads(session.nickname.lower())
                removed = False
                with self._lock:
                    key = session.nickname.lower()
                    if self.clients.get(key) is session:
                        del self.clients[key]
                        removed = True
                session.close()
                if removed:
                    self.log(f"DISCONNECTED: {session.nickname}")
                    if not session.terminated_by_admin:
                        with self._lock:
                            self._recent_departures[session.nickname.lower()] = time.monotonic()
                    self._broadcast_presence()
                    if not session.terminated_by_admin:
                        self._broadcast_system(
                            f"{session.nickname} left the chat", room="General"
                        )
            else:
                try:
                    conn.close()
                except OSError:
                    pass

    @staticmethod
    def _send_auth_error(conn: socket.socket, code: str, message: str) -> None:
        try:
            send_frame(conn, MsgType.AUTH_ERROR, {"code": code, "message": message})
        except (OSError, ProtocolError):
            pass

    def _is_auth_rate_limited(self, ip: str, nick_lower: str) -> bool:
        key = (ip, nick_lower)
        now = time.monotonic()
        with self._lock:
            attempts = [
                t for t in self._auth_failures.get(key, []) if now - t < AUTH_FAIL_WINDOW_SEC
            ]
            self._auth_failures[key] = attempts
            return len(attempts) >= AUTH_FAIL_MAX_ATTEMPTS

    def _record_auth_failure(self, ip: str, nick_lower: str) -> None:
        key = (ip, nick_lower)
        now = time.monotonic()
        with self._lock:
            attempts = [
                t for t in self._auth_failures.get(key, []) if now - t < AUTH_FAIL_WINDOW_SEC
            ]
            attempts.append(now)
            self._auth_failures[key] = attempts

    def _build_capped_history(
        self, rooms: list[str], since_ts: int | None
    ) -> dict[str, list[dict[str, Any]]]:
        """Collect room history without raw file bytes and cap total serialized size."""
        history: dict[str, list[dict[str, Any]]] = {
            room: self.storage.get_room_history(
                room, limit=MAX_HISTORY_PER_ROOM, since_ts=since_ts
            )
            for room in rooms
        }
        # Trim oldest messages across rooms if serialized history exceeds budget
        while True:
            try:
                encoded = encode_frame(MsgType.AUTH_OK, {"history": history})
                if len(encoded) <= MAX_AUTH_HISTORY_BYTES:
                    break
            except ProtocolError:
                pass
            trimmed = False
            for room in rooms:
                if history[room]:
                    history[room].pop(0)
                    trimmed = True
            if not trimmed:
                break
        return history

    def _authenticate(
        self, conn: socket.socket, addr: tuple[str, int], payload: dict[str, Any]
    ) -> tuple[ClientSession, bool] | None:
        ip = addr[0]
        raw_client_ip = payload.get("client_ip")
        if (
            addr[0] in self.trusted_gateways
            and isinstance(raw_client_ip, str)
            and raw_client_ip.strip()
        ):
            ip = raw_client_ip.strip()

        raw_nick = re.sub(r"\s+", " ", str(payload.get("nickname", ""))).strip()
        if (
            not raw_nick
            or len(raw_nick) > MAX_NICKNAME_LENGTH
            or not NAME_PATTERN.match(raw_nick)
        ):
            self._send_auth_error(
                conn,
                "INVALID_NICKNAME",
                f"Nickname must be 1-{MAX_NICKNAME_LENGTH} characters (letters, numbers, spaces, _ or -).",
            )
            return None

        nick_lower = raw_nick.lower()
        is_admin = bool(payload.get("is_admin", False))

        if nick_lower in RESERVED_NICKNAMES or (
            not is_admin and nick_lower in ADMIN_ONLY_NICKNAMES
        ):
            self._send_auth_error(
                conn,
                "RESERVED_NICKNAME",
                f"Nickname '{raw_nick}' is reserved.",
            )
            return None

        ban_entry = self.ban_manager.is_banned(
            raw_nick, ip=ip, check_ip=self.check_ip_bans
        )
        if ban_entry is not None:
            self._send_auth_error(
                conn,
                "BANNED",
                f"You are banned from this server. Reason: {ban_entry.get('reason', 'Banned')}",
            )
            return None

        password = str(payload.get("password", ""))
        if is_admin:
            if self._is_auth_rate_limited(ip, nick_lower):
                self._send_auth_error(
                    conn,
                    "RATE_LIMITED",
                    "Too many failed admin login attempts. Please wait a minute.",
                )
                return None
            if not self.admin_password or not hmac.compare_digest(
                password.encode("utf-8"), self.admin_password.encode("utf-8")
            ):
                self._record_auth_failure(ip, nick_lower)
                self._send_auth_error(
                    conn, "INVALID_ADMIN_PASSWORD", "Incorrect admin password."
                )
                return None
            issued_token = ""
        else:
            req_token = payload.get("resume_token")
            ok_claim, issued_token = self.storage.verify_or_claim_nickname(
                raw_nick,
                req_token if isinstance(req_token, str) else None,
                ttl_days=self.nick_claim_ttl_days,
            )
            if not ok_claim:
                self._send_auth_error(
                    conn,
                    "NICKNAME_CLAIMED",
                    "This name belongs to someone else. Pick another name.",
                )
                return None

        color = str(payload.get("avatar_color", "")).strip()
        if not color.startswith("#") or len(color) not in (4, 7):
            color = AVATAR_COLORS[sum(ord(ch) for ch in raw_nick) % len(AVATAR_COLORS)]

        since_raw = payload.get("since")
        since_ts = int(since_raw) if isinstance(since_raw, (int, float)) else None

        took_over = False
        with self._lock:
            existing = self.clients.get(nick_lower)
            if existing is not None:
                if existing._closed:
                    del self.clients[nick_lower]
                else:
                    self._send_auth_error(
                        conn,
                        "NICKNAME_TAKEN",
                        f"Nickname '{raw_nick}' is already active. Only one session per name is allowed.",
                    )
                    return None

            rooms_snapshot = list(self.rooms)
            history = self._build_capped_history(rooms_snapshot, since_ts=since_ts)
            dm_history = self.storage.get_missed_dms_for_user(
                raw_nick, since_ts=since_ts if since_ts is not None else 0
            )

            session = ClientSession(
                sock=conn,
                addr=(ip, addr[1]),
                nickname=raw_nick,
                role="admin" if is_admin else "user",
                avatar_color=color,
                joined_rooms=set(rooms_snapshot),
            )
            self.clients[nick_lower] = session

            include_ip = session.role == "admin"
            auth_ok_payload: dict[str, Any] = {
                "nickname": session.nickname,
                "role": session.role,
                "avatar_color": session.avatar_color,
                "rooms": rooms_snapshot,
                "users": [c.to_public_dict(include_ip=include_ip) for c in self.clients.values()],
                "history": history,
                "dm_history": dm_history,
                "server_info": {"host": self.host, "port": self.port},
            }
            if issued_token:
                auth_ok_payload["resume_token"] = issued_token
            if session.role == "admin":
                auth_ok_payload["bans"] = self.ban_manager.list_bans()

        if not session.send_sync(MsgType.AUTH_OK, auth_ok_payload):
            with self._lock:
                if self.clients.get(nick_lower) is session:
                    del self.clients[nick_lower]
            session.close()
            return None

        session.start_writer()
        return session, took_over

    @staticmethod
    def _validate_room_name(raw_room: Any) -> str | None:
        if not isinstance(raw_room, str):
            return None
        room = raw_room.strip()
        if not room or len(room) > MAX_ROOM_NAME_LENGTH or not NAME_PATTERN.match(room):
            return None
        return room

    @staticmethod
    def _sanitize_reply_to(raw_reply: Any) -> dict[str, str] | None:
        if not isinstance(raw_reply, dict):
            return None
        mid = str(raw_reply.get("msg_id", "")).strip()
        sender = str(raw_reply.get("sender", "")).strip()
        snippet = str(raw_reply.get("snippet", "")).strip()[:120]
        if not mid or not sender:
            return None
        return {"msg_id": mid, "sender": sender, "snippet": snippet}

    def _dispatch_message(self, session: ClientSession, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        payload = msg.get("payload")
        if not isinstance(payload, dict):
            session.send(MsgType.ERROR, {"message": "Payload must be an object."})
            return

        if mtype == MsgType.ROOM_MSG:
            self._handle_room_msg(session, payload)
        elif mtype == MsgType.DM_MSG:
            self._handle_dm_msg(session, payload)
        elif mtype == MsgType.FILE_MSG:
            self._handle_file_msg(session, payload)
        elif mtype == MsgType.FILE_BEGIN:
            self._handle_file_begin(session, payload)
        elif mtype == MsgType.FILE_CHUNK:
            self._handle_file_chunk(session, payload)
        elif mtype == MsgType.FILE_END:
            self._handle_file_end(session, payload)
        elif mtype == MsgType.FILE_ABORT:
            self._handle_file_abort(session, payload)
        elif mtype == MsgType.FILE_GET:
            self._handle_file_get(session, payload)
        elif mtype == MsgType.HISTORY_GET:
            self._handle_history_get(session, payload)
        elif mtype == MsgType.TYPING:
            self._handle_typing(session, payload)
        elif mtype == MsgType.REACT:
            self._handle_react(session, payload)
        elif mtype == MsgType.CREATE_ROOM:
            self._handle_create_room(session, payload)
        elif mtype == MsgType.JOIN_ROOM:
            self._handle_join_room(session, payload)
        elif mtype == MsgType.PING:
            session.send(
                MsgType.PONG,
                {"sent_at": payload.get("sent_at"), "server_time": time.time()},
            )
        elif mtype == MsgType.ADMIN_CMD:
            self._handle_admin_cmd(session, payload)
        else:
            session.send(MsgType.ERROR, {"message": f"Unknown message type: {mtype}"})

    def _handle_room_msg(self, session: ClientSession, payload: dict[str, Any]) -> None:
        raw_room = payload.get("room", "General")
        raw_text = payload.get("text", "")
        if not isinstance(raw_room, str) or not isinstance(raw_text, str):
            session.send(MsgType.ERROR, {"message": "Invalid room or text field."})
            return

        room = raw_room.strip()
        text = raw_text.strip()
        if not text:
            return
        if len(text) > MAX_MESSAGE_LENGTH:
            session.send(
                MsgType.ERROR,
                {"message": f"Message exceeds {MAX_MESSAGE_LENGTH} character limit."},
            )
            return

        with self._lock:
            canonical_room = next(
                (r for r in self.rooms if r.lower() == room.lower()), None
            )
            if canonical_room is None:
                session.send(MsgType.ERROR, {"message": f"Room '{room}' does not exist."})
                return
            session.joined_rooms.add(canonical_room)
            record: dict[str, Any] = {
                "msg_id": uuid.uuid4().hex[:12],
                "room": canonical_room,
                "sender": session.nickname,
                "role": session.role,
                "avatar_color": session.avatar_color,
                "text": text,
                "ts": utc_now_ms(),
                "iso_ts": utc_iso_now(),
                "timestamp": local_time_str(),
                "reactions": {},
            }
            client_id = payload.get("client_id")
            if isinstance(client_id, str) and client_id:
                record["client_id"] = client_id[:64]
            reply_to = self._sanitize_reply_to(payload.get("reply_to"))
            if reply_to:
                record["reply_to"] = reply_to

            self.storage.save_message("room", canonical_room.lower(), record)
            targets = list(self.clients.values())

        for client in targets:
            client.send(MsgType.ROOM_MSG, record)

    def _handle_dm_msg(self, session: ClientSession, payload: dict[str, Any]) -> None:
        raw_to = payload.get("to", "")
        raw_text = payload.get("text", "")
        if not isinstance(raw_to, str) or not isinstance(raw_text, str):
            session.send(MsgType.ERROR, {"message": "Invalid recipient or text field."})
            return

        target_nick = raw_to.strip()
        text = raw_text.strip()
        if not target_nick or not text:
            return
        if len(text) > MAX_MESSAGE_LENGTH:
            session.send(
                MsgType.ERROR,
                {"message": f"Message exceeds {MAX_MESSAGE_LENGTH} character limit."},
            )
            return

        with self._lock:
            recipient = self.clients.get(target_nick.lower())
            canonical_target = recipient.nickname if recipient else target_nick

            record: dict[str, Any] = {
                "msg_id": uuid.uuid4().hex[:12],
                "from": session.nickname,
                "to": canonical_target,
                "role": session.role,
                "avatar_color": session.avatar_color,
                "text": text,
                "ts": utc_now_ms(),
                "iso_ts": utc_iso_now(),
                "timestamp": local_time_str(),
                "reactions": {},
            }
            if recipient is None:
                record["offline_queued"] = True
            client_id = payload.get("client_id")
            if isinstance(client_id, str) and client_id:
                record["client_id"] = client_id[:64]
            reply_to = self._sanitize_reply_to(payload.get("reply_to"))
            if reply_to:
                record["reply_to"] = reply_to

            self.storage.save_message(
                "dm", canonical_dm_key(session.nickname, canonical_target), record
            )

        session.send(MsgType.DM_MSG, record)
        if recipient is not None and recipient is not session:
            recipient.send(MsgType.DM_MSG, record)

    @staticmethod
    def _detect_mime_type(raw_bytes: bytes) -> str:
        """Detect real MIME type server-side via Pillow or magic bytes (never trust client)."""
        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                fmt = (opened.format or "").upper()
                pillow_map = {
                    "PNG": "image/png",
                    "JPEG": "image/jpeg",
                    "GIF": "image/gif",
                    "WEBP": "image/webp",
                }
                if fmt in pillow_map:
                    return pillow_map[fmt]
        except Exception:
            pass

        head = raw_bytes[:512].lstrip().lower()
        if head.startswith(b"%pdf-"):
            return "application/pdf"
        if head.startswith(b"pk\x03\x04"):
            return "application/zip"
        if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
            return "image/svg+xml"
        if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
            return "text/html"
        return "application/octet-stream"

    @staticmethod
    def _make_thumbnail_b64(raw_bytes: bytes, mime_type: str) -> str | None:
        if not mime_type.startswith("image/"):
            return None
        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                img = opened.convert("RGB")
                img.thumbnail((240, 180), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=72)
                data = buf.getvalue()
                if len(data) <= MAX_THUMBNAIL_BYTES:
                    return base64.b64encode(data).decode("ascii")
        except Exception:
            return None
        return None

    def _handle_file_msg(self, session: ClientSession, payload: dict[str, Any]) -> None:
        target_type = payload.get("target_type", "room")
        target = payload.get("target", "General")
        raw_filename = payload.get("filename", "attachment.bin")
        mime_type = payload.get("mime_type", "application/octet-stream")
        data_b64 = payload.get("data_b64", "")
        caption = payload.get("caption", "")

        if not all(
            isinstance(v, str)
            for v in (target_type, target, raw_filename, mime_type, data_b64, caption)
        ):
            session.send(MsgType.ERROR, {"message": "Invalid file payload field types."})
            return

        target = target.strip()
        filename = Path(raw_filename).name or "attachment.bin"
        caption = caption.strip()
        if len(caption) > MAX_MESSAGE_LENGTH:
            session.send(
                MsgType.ERROR,
                {"message": f"Caption exceeds {MAX_MESSAGE_LENGTH} character limit."},
            )
            return

        try:
            raw_bytes = base64.b64decode(data_b64.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError):
            session.send(MsgType.ERROR, {"message": "Invalid base64 file data."})
            return

        real_size = len(raw_bytes)
        if real_size <= 0 or real_size > MAX_FILE_SIZE:
            session.send(
                MsgType.ERROR,
                {
                    "message": f"Invalid file or exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB limit."
                },
            )
            return

        detected_mime = self._detect_mime_type(raw_bytes)
        thumb_b64 = self._make_thumbnail_b64(raw_bytes, detected_mime)

        record: dict[str, Any] = {
            "msg_id": uuid.uuid4().hex[:12],
            "target_type": target_type,
            "target": target,
            "sender": session.nickname,
            "role": session.role,
            "avatar_color": session.avatar_color,
            "filename": filename,
            "file_id": "",
            "file_size": real_size,
            "mime_type": detected_mime,
            "thumb_b64": thumb_b64,
            "caption": caption,
            "ts": utc_now_ms(),
            "iso_ts": utc_iso_now(),
            "timestamp": local_time_str(),
            "reactions": {},
        }
        client_id = payload.get("client_id")
        if isinstance(client_id, str) and client_id:
            record["client_id"] = client_id[:64]

        with self._lock:
            if target_type == "room":
                canonical_room = next(
                    (r for r in self.rooms if r.lower() == target.lower()), None
                )
                if canonical_room is None:
                    session.send(
                        MsgType.ERROR, {"message": f"Room '{target}' does not exist."}
                    )
                    return
                file_id = self.storage.save_upload(raw_bytes)
                record["file_id"] = file_id
                record["target"] = canonical_room
                self.storage.save_message("room", canonical_room.lower(), record)
                targets = list(self.clients.values())
            elif target_type == "dm":
                recipient = self.clients.get(target.lower())
                if recipient is None:
                    session.send(
                        MsgType.ERROR, {"message": f"User '{target}' is not online."}
                    )
                    return
                file_id = self.storage.save_upload(raw_bytes)
                record["file_id"] = file_id
                record["target"] = recipient.nickname
                self.storage.save_message(
                    "dm",
                    canonical_dm_key(session.nickname, recipient.nickname),
                    record,
                )
                targets = [session] if recipient is session else [session, recipient]
            else:
                session.send(MsgType.ERROR, {"message": "Invalid file target_type."})
                return

        for client in targets:
            client.send(MsgType.FILE_MSG, record)

    def _handle_file_get(self, session: ClientSession, payload: dict[str, Any]) -> None:
        file_id = payload.get("file_id", "")
        if not isinstance(file_id, str) or not file_id.strip():
            session.send(MsgType.ERROR, {"message": "Invalid file_id."})
            return
        file_id = file_id.strip()
        disk_path = self.storage.get_upload_path(file_id)
        mem_bytes = None if disk_path is not None else self.storage.read_upload(file_id)
        if disk_path is None and mem_bytes is None:
            session.send(MsgType.ERROR, {"message": "Attachment not found."})
            return
        meta = self.storage.get_file_record(file_id) or {}
        filename = str(meta.get("filename", "attachment"))
        mime_type = str(meta.get("mime_type", "application/octet-stream"))
        file_size = disk_path.stat().st_size if disk_path is not None else len(mem_bytes or b"")
        total_chunks = max(1, (file_size + FILE_CHUNK_SIZE - 1) // FILE_CHUNK_SIZE)

        def _stream_download() -> None:
            hasher = hashlib.sha256()
            if not session.send_chunk_paced(
                MsgType.FILE_BEGIN,
                {
                    "direction": "download",
                    "file_id": file_id,
                    "filename": filename,
                    "mime_type": mime_type,
                    "file_size": file_size,
                    "chunk_size": FILE_CHUNK_SIZE,
                    "total_chunks": total_chunks,
                },
            ):
                return
            idx = 0
            if disk_path is not None:
                try:
                    with disk_path.open("rb") as fh:
                        while not session._closed:
                            chunk = fh.read(FILE_CHUNK_SIZE)
                            if not chunk:
                                break
                            hasher.update(chunk)
                            if not session.send_chunk_paced(
                                MsgType.FILE_CHUNK,
                                {
                                    "direction": "download",
                                    "file_id": file_id,
                                    "index": idx,
                                    "data_b64": base64.b64encode(chunk).decode("ascii"),
                                },
                            ):
                                return
                            idx += 1
                except OSError:
                    return
            else:
                data = mem_bytes or b""
                for offset in range(0, len(data), FILE_CHUNK_SIZE):
                    if session._closed:
                        return
                    chunk = data[offset : offset + FILE_CHUNK_SIZE]
                    hasher.update(chunk)
                    if not session.send_chunk_paced(
                        MsgType.FILE_CHUNK,
                        {
                            "direction": "download",
                            "file_id": file_id,
                            "index": idx,
                            "data_b64": base64.b64encode(chunk).decode("ascii"),
                        },
                    ):
                        return
                    idx += 1
            session.send_chunk_paced(
                MsgType.FILE_END,
                {
                    "direction": "download",
                    "file_id": file_id,
                    "file_size": file_size,
                    "sha256": hasher.hexdigest(),
                },
            )

        threading.Thread(
            target=_stream_download,
            name=f"FileStream-{file_id[:8]}",
            daemon=True,
        ).start()

    # ------------------------------------------------------------------
    # Streaming Chunked File Uploads (up to 200 MB)
    # ------------------------------------------------------------------

    @staticmethod
    def _detect_mime_type_from_path(path: Path) -> str:
        try:
            with Image.open(path) as opened:
                fmt = (opened.format or "").upper()
                pillow_map = {
                    "PNG": "image/png",
                    "JPEG": "image/jpeg",
                    "GIF": "image/gif",
                    "WEBP": "image/webp",
                }
                if fmt in pillow_map:
                    return pillow_map[fmt]
        except Exception:
            pass
        try:
            with path.open("rb") as fh:
                head = fh.read(512)
        except OSError:
            head = b""
        return TCPChatServer._detect_mime_type(head)

    @staticmethod
    def _make_thumbnail_b64_from_path(path: Path, mime_type: str) -> str | None:
        if not mime_type.startswith("image/"):
            return None
        try:
            if path.stat().st_size > 25 * 1024 * 1024:
                return None
            with Image.open(path) as opened:
                img = opened.convert("RGB")
                img.thumbnail((240, 180), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=72)
                data = buf.getvalue()
                if len(data) <= MAX_THUMBNAIL_BYTES:
                    return base64.b64encode(data).decode("ascii")
        except Exception:
            return None
        return None

    def _abort_upload_entry(self, upload: _ActiveUpload) -> None:
        try:
            upload.fh.close()
        except OSError:
            pass
        self.storage.remove_partial(upload.tmp_path)

    def _cleanup_session_uploads(self, owner_key: str) -> None:
        with self._uploads_lock:
            stale = [
                uid
                for uid, up in self._active_uploads.items()
                if up.owner_key == owner_key
            ]
            removed = [self._active_uploads.pop(uid) for uid in stale]
        for up in removed:
            self._abort_upload_entry(up)

    def _cleanup_idle_uploads(self) -> None:
        if self.upload_idle_timeout <= 0:
            return
        now = time.monotonic()
        with self._uploads_lock:
            stale = [
                uid
                for uid, up in self._active_uploads.items()
                if (now - up.last_activity) > self.upload_idle_timeout
            ]
            removed = [self._active_uploads.pop(uid) for uid in stale]
        for up in removed:
            self.log(f"UPLOAD TIMEOUT: cleaning abandoned upload {up.upload_id}", level=logging.WARNING)
            self._abort_upload_entry(up)

    def _handle_file_begin(self, session: ClientSession, payload: dict[str, Any]) -> None:
        upload_id = str(payload.get("upload_id", "")).strip()
        target_type = payload.get("target_type", "room")
        target = payload.get("target", "General")
        raw_filename = payload.get("filename", "attachment.bin")
        mime_type = payload.get("mime_type", "application/octet-stream")
        caption = payload.get("caption", "")
        size = payload.get("size")

        if (
            not upload_id
            or len(upload_id) > 64
            or not isinstance(target_type, str)
            or not isinstance(target, str)
            or not isinstance(raw_filename, str)
            or not isinstance(mime_type, str)
            or not isinstance(caption, str)
            or isinstance(size, bool)
            or not isinstance(size, int)
        ):
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Invalid FILE_BEGIN payload."},
            )
            return

        if size <= 0 or size > MAX_FILE_SIZE:
            session.send(
                MsgType.ERROR,
                {
                    "upload_id": upload_id,
                    "message": f"Invalid file or exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB limit.",
                },
            )
            return

        target = target.strip()
        filename = Path(raw_filename).name or "attachment.bin"
        caption = caption.strip()
        if len(caption) > MAX_MESSAGE_LENGTH:
            session.send(
                MsgType.ERROR,
                {
                    "upload_id": upload_id,
                    "message": f"Caption exceeds {MAX_MESSAGE_LENGTH} character limit.",
                },
            )
            return

        with self._lock:
            if target_type == "room":
                canonical = next((r for r in self.rooms if r.lower() == target.lower()), None)
                if canonical is None:
                    session.send(
                        MsgType.ERROR,
                        {"upload_id": upload_id, "message": f"Room '{target}' does not exist."},
                    )
                    return
                resolved_target = canonical
            elif target_type == "dm":
                recipient = self.clients.get(target.lower())
                if recipient is None:
                    session.send(
                        MsgType.ERROR,
                        {"upload_id": upload_id, "message": f"User '{target}' is not online."},
                    )
                    return
                resolved_target = recipient.nickname
            else:
                session.send(
                    MsgType.ERROR,
                    {"upload_id": upload_id, "message": "Invalid file target_type."},
                )
                return

        owner_key = session.nickname.lower()
        with self._uploads_lock:
            if upload_id in self._active_uploads:
                session.send(
                    MsgType.ERROR,
                    {"upload_id": upload_id, "message": "Duplicate upload_id."},
                )
                return
            user_count = sum(
                1 for up in self._active_uploads.values() if up.owner_key == owner_key
            )
            if user_count >= MAX_CONCURRENT_UPLOADS_PER_USER:
                session.send(
                    MsgType.ERROR,
                    {
                        "upload_id": upload_id,
                        "message": "Too many concurrent uploads. Wait for one to finish.",
                    },
                )
                return

        tmp_path = self.storage.get_partial_path(upload_id)
        try:
            fh = tmp_path.open("wb")
        except OSError:
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Failed to open upload temp file."},
            )
            return

        client_id = str(payload.get("client_id", ""))[:64]
        up = _ActiveUpload(
            upload_id=upload_id,
            owner_key=owner_key,
            target_type=target_type,
            target=resolved_target,
            filename=filename,
            expected_size=size,
            mime_type=mime_type,
            caption=caption,
            client_id=client_id,
            tmp_path=tmp_path,
            fh=fh,
            hasher=hashlib.sha256(),
            last_activity=time.monotonic(),
        )
        with self._uploads_lock:
            self._active_uploads[upload_id] = up

        session.send(
            MsgType.FILE_PROGRESS,
            {
                "upload_id": upload_id,
                "status": "ready",
                "received": 0,
                "total": size,
            },
        )

    def _handle_file_chunk(self, session: ClientSession, payload: dict[str, Any]) -> None:
        upload_id = str(payload.get("upload_id", "")).strip()
        index = payload.get("index")
        data_b64 = payload.get("data_b64")
        if (
            not upload_id
            or isinstance(index, bool)
            or not isinstance(index, int)
            or not isinstance(data_b64, str)
        ):
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Invalid FILE_CHUNK payload."},
            )
            return

        with self._uploads_lock:
            up = self._active_uploads.get(upload_id)
        if up is None or up.owner_key != session.nickname.lower():
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Unknown or expired upload_id."},
            )
            return

        if index != up.next_index:
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Out-of-order file chunk."},
            )
            return

        try:
            chunk = base64.b64decode(data_b64.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError):
            session.send(MsgType.ERROR, {"upload_id": upload_id, "message": "Invalid chunk base64."})
            return

        if not chunk or len(chunk) > FILE_CHUNK_SIZE:
            session.send(MsgType.ERROR, {"upload_id": upload_id, "message": "Invalid chunk size."})
            return

        if up.received_bytes + len(chunk) > up.expected_size:
            with self._uploads_lock:
                self._active_uploads.pop(upload_id, None)
            self._abort_upload_entry(up)
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Upload exceeded declared file size."},
            )
            return

        try:
            up.fh.write(chunk)
        except OSError:
            with self._uploads_lock:
                self._active_uploads.pop(upload_id, None)
            self._abort_upload_entry(up)
            session.send(MsgType.ERROR, {"upload_id": upload_id, "message": "Disk write failed."})
            return

        up.hasher.update(chunk)
        up.received_bytes += len(chunk)
        up.next_index += 1
        up.last_activity = time.monotonic()

        session.send(
            MsgType.FILE_PROGRESS,
            {
                "upload_id": upload_id,
                "status": "ack",
                "index": index,
                "received": up.received_bytes,
                "total": up.expected_size,
            },
        )

    def _handle_file_end(self, session: ClientSession, payload: dict[str, Any]) -> None:
        upload_id = str(payload.get("upload_id", "")).strip()
        expected_sha = str(payload.get("sha256", "")).strip().lower()
        with self._uploads_lock:
            up = self._active_uploads.get(upload_id)
            if up is None or up.owner_key != session.nickname.lower():
                session.send(
                    MsgType.ERROR,
                    {"upload_id": upload_id, "message": "Unknown upload_id."},
                )
                return
            self._active_uploads.pop(upload_id, None)

        try:
            up.fh.flush()
            up.fh.close()
        except OSError:
            self.storage.remove_partial(up.tmp_path)
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Failed to finalize upload."},
            )
            return

        if up.received_bytes != up.expected_size:
            self.storage.remove_partial(up.tmp_path)
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Incomplete upload size mismatch."},
            )
            return

        actual_sha = up.hasher.hexdigest()
        if expected_sha and expected_sha != actual_sha:
            self.storage.remove_partial(up.tmp_path)
            session.send(
                MsgType.ERROR,
                {"upload_id": upload_id, "message": "Upload SHA-256 verification failed."},
            )
            return

        detected_mime = self._detect_mime_type_from_path(up.tmp_path)
        thumb_b64 = self._make_thumbnail_b64_from_path(up.tmp_path, detected_mime)
        file_id = self.storage.finalize_partial_upload(up.tmp_path)

        record: dict[str, Any] = {
            "msg_id": uuid.uuid4().hex[:12],
            "target_type": up.target_type,
            "target": up.target,
            "sender": session.nickname,
            "role": session.role,
            "avatar_color": session.avatar_color,
            "filename": up.filename,
            "file_id": file_id,
            "file_size": up.received_bytes,
            "mime_type": detected_mime,
            "sha256": actual_sha,
            "thumb_b64": thumb_b64,
            "caption": up.caption,
            "ts": utc_now_ms(),
            "iso_ts": utc_iso_now(),
            "timestamp": local_time_str(),
            "reactions": {},
        }
        if up.client_id:
            record["client_id"] = up.client_id

        with self._lock:
            if up.target_type == "room":
                self.storage.save_message("room", up.target.lower(), record)
                targets = list(self.clients.values())
            else:
                recipient = self.clients.get(up.target.lower())
                self.storage.save_message(
                    "dm",
                    canonical_dm_key(session.nickname, up.target),
                    record,
                )
                targets = (
                    [session]
                    if recipient is None or recipient is session
                    else [session, recipient]
                )

        for client in targets:
            client.send(MsgType.FILE_MSG, record)

        session.send(
            MsgType.FILE_PROGRESS,
            {
                "upload_id": upload_id,
                "status": "complete",
                "file_id": file_id,
                "sha256": actual_sha,
                "received": up.received_bytes,
                "total": up.expected_size,
            },
        )

    def _handle_file_abort(self, session: ClientSession, payload: dict[str, Any]) -> None:
        upload_id = str(payload.get("upload_id", "")).strip()
        with self._uploads_lock:
            up = self._active_uploads.get(upload_id)
            if up is None or up.owner_key != session.nickname.lower():
                return
            self._active_uploads.pop(upload_id, None)
        self._abort_upload_entry(up)
        session.send(
            MsgType.FILE_PROGRESS,
            {"upload_id": upload_id, "status": "aborted"},
        )

    def _handle_history_get(self, session: ClientSession, payload: dict[str, Any]) -> None:
        target_type = payload.get("target_type", "room")
        target = payload.get("target", "")
        before_ts = payload.get("before_ts")
        before_rowid = payload.get("before_rowid")
        limit = payload.get("limit", 30)
        if not isinstance(target_type, str) or not isinstance(target, str):
            session.send(MsgType.ERROR, {"message": "Invalid history request."})
            return
        try:
            limit_int = max(1, min(100, int(limit)))
            before_int = int(before_ts) if before_ts is not None else None
            rowid_int = int(before_rowid) if before_rowid is not None else None
        except (TypeError, ValueError):
            session.send(MsgType.ERROR, {"message": "Invalid history pagination values."})
            return

        if target_type == "room":
            messages, has_more, next_cursor = self.storage.get_history_page(
                "room", target.strip().lower(), limit=limit_int,
                before_ts=before_int, before_rowid=rowid_int,
            )
        elif target_type == "dm":
            messages, has_more, next_cursor = self.storage.get_history_page(
                "dm", canonical_dm_key(session.nickname, target), limit=limit_int,
                before_ts=before_int, before_rowid=rowid_int,
            )
        else:
            session.send(MsgType.ERROR, {"message": "Invalid target_type."})
            return

        session.send(
            MsgType.HISTORY_DATA,
            {
                "target_type": target_type,
                "target": target,
                "messages": messages,
                "has_more": has_more,
                "next_cursor": next_cursor,
            },
        )

    def _handle_typing(self, session: ClientSession, payload: dict[str, Any]) -> None:
        target_type = payload.get("target_type", "room")
        target = payload.get("target", "General")
        is_typing = payload.get("is_typing", False)
        if not isinstance(target_type, str) or not isinstance(target, str):
            return
        target = target.strip()

        out = {
            "nickname": session.nickname,
            "target_type": target_type,
            "target": target,
            "is_typing": bool(is_typing),
        }
        with self._lock:
            if target_type == "room":
                targets = [
                    c
                    for c in self.clients.values()
                    if c is not session and target in c.joined_rooms
                ]
            elif target_type == "dm":
                recipient = self.clients.get(target.lower())
                targets = [recipient] if (recipient and recipient is not session) else []
            else:
                targets = []

        for client in targets:
            client.send(MsgType.TYPING, out)

    def _handle_react(self, session: ClientSession, payload: dict[str, Any]) -> None:
        msg_id = payload.get("msg_id", "")
        emoji = payload.get("emoji", "")
        if not isinstance(msg_id, str) or not isinstance(emoji, str):
            return
        msg_id = msg_id.strip()
        emoji = emoji.strip()
        if not msg_id or not emoji or len(emoji) > 16:
            return

        meta = self.storage.get_message_meta(msg_id)
        if meta is None:
            return

        if meta["conv_type"] == "dm":
            participants = meta.get("participants") or set()
            if session.nickname.lower() not in participants:
                session.send(
                    MsgType.ERROR,
                    {"message": "Not authorized to react to this private message."},
                )
                return

        reactions = self.storage.toggle_reaction(msg_id, session.nickname, emoji)
        if reactions is None:
            return

        update_payload = {
            "msg_id": msg_id,
            "target_type": meta["conv_type"],
            "target": meta["target"],
            "reactions": reactions,
        }
        with self._lock:
            if meta["conv_type"] == "dm" and meta["participants"]:
                targets = [
                    self.clients[nick]
                    for nick in meta["participants"]
                    if nick in self.clients
                ]
            else:
                targets = list(self.clients.values())

        for client in targets:
            client.send(MsgType.REACT_UPDATE, update_payload)

    def _handle_create_room(self, session: ClientSession, payload: dict[str, Any]) -> None:
        room = self._validate_room_name(payload.get("room"))
        if room is None:
            session.send(
                MsgType.ERROR,
                {
                    "message": f"Room name must be 1-{MAX_ROOM_NAME_LENGTH} characters (letters, numbers, spaces, _ or -)."
                },
            )
            return

        created = False
        with self._lock:
            existing = next((r for r in self.rooms if r.lower() == room.lower()), None)
            if existing is None:
                if len(self.rooms) >= MAX_ROOMS:
                    session.send(
                        MsgType.ERROR,
                        {"message": f"Maximum room limit ({MAX_ROOMS}) reached."},
                    )
                    return
                self.storage.create_room(room)
                self.rooms = self.storage.list_rooms()
                created = True
                target_room = room
            else:
                target_room = existing
            session.joined_rooms.add(target_room)

        self._broadcast_presence()
        if created:
            self.log(f"ROOM CREATED: #{target_room} by {session.nickname}")
            self._broadcast_system(
                f"{session.nickname} created room #{target_room}", room=target_room
            )

    def _handle_join_room(self, session: ClientSession, payload: dict[str, Any]) -> None:
        room = self._validate_room_name(payload.get("room"))
        if room is None:
            session.send(
                MsgType.ERROR,
                {
                    "message": f"Room name must be 1-{MAX_ROOM_NAME_LENGTH} characters (letters, numbers, spaces, _ or -)."
                },
            )
            return
        with self._lock:
            existing = next((r for r in self.rooms if r.lower() == room.lower()), None)
            if existing is None:
                session.send(
                    MsgType.ERROR,
                    {"message": f"Room '{room}' does not exist."},
                )
                return
            session.joined_rooms.add(existing)
        self._broadcast_presence()

    def _handle_admin_cmd(self, session: ClientSession, payload: dict[str, Any]) -> None:
        if session.role != "admin":
            session.send(MsgType.ERROR, {"message": "Admin privileges required."})
            return

        action = str(payload.get("action", "")).strip().lower()
        target_nick = str(payload.get("target", "")).strip()
        reason = str(payload.get("reason", "")).strip()

        if action == "kick":
            with self._lock:
                target = self.clients.get(target_nick.lower())
                if target is None:
                    session.send(
                        MsgType.ERROR, {"message": f"User '{target_nick}' is not online."}
                    )
                    return
                if target is session or target.role == "admin":
                    session.send(
                        MsgType.ERROR, {"message": "Cannot kick yourself or another admin."}
                    )
                    return
                target.terminated_by_admin = True
                real_nick = target.nickname

            kick_reason = reason or "Kicked by administrator"
            target.send_sync(
                MsgType.KICKED, {"by": session.nickname, "reason": kick_reason}
            )
            target.close()
            self.storage.record_audit(session.nickname, "kick", real_nick, kick_reason)
            self.log(f"ADMIN KICK: {real_nick} by {session.nickname} ({kick_reason})")
            self._broadcast_system(
                f"{real_nick} was kicked by {session.nickname}: {kick_reason}",
                level="admin",
            )

        elif action == "ban":
            if not target_nick:
                session.send(MsgType.ERROR, {"message": "Target nickname is required."})
                return
            with self._lock:
                target = self.clients.get(target_nick.lower())
                if target is session or (target is not None and target.role == "admin"):
                    session.send(
                        MsgType.ERROR, {"message": "Cannot ban yourself or another admin."}
                    )
                    return
                real_nick = target.nickname if target else target_nick
                target_ip = target.addr[0] if target else None
                if target is not None:
                    target.terminated_by_admin = True

            ban_reason = reason or "Banned by administrator"
            self.ban_manager.ban(
                real_nick, banned_by=session.nickname, reason=ban_reason, ip=target_ip
            )
            if target is not None:
                target.send_sync(
                    MsgType.BANNED, {"by": session.nickname, "reason": ban_reason}
                )
                target.close()

            self.storage.record_audit(session.nickname, "ban", real_nick, ban_reason)
            self.log(f"ADMIN BAN: {real_nick} by {session.nickname} ({ban_reason})")
            self._broadcast_system(
                f"{real_nick} was banned by {session.nickname}: {ban_reason}",
                level="admin",
            )
            self._send_ban_list_to_admins()

        elif action == "unban":
            if not target_nick:
                session.send(MsgType.ERROR, {"message": "Target nickname is required."})
                return
            if self.ban_manager.unban(target_nick):
                self.storage.record_audit(session.nickname, "unban", target_nick, "")
                self.log(f"ADMIN UNBAN: {target_nick} by {session.nickname}")
                self._broadcast_system(
                    f"{target_nick} was unbanned by {session.nickname}",
                    level="admin",
                )
                self._send_ban_list_to_admins()
            else:
                session.send(
                    MsgType.ERROR, {"message": f"'{target_nick}' is not in the ban list."}
                )

        elif action == "announce":
            text = str(payload.get("text", "")).strip()
            if not text:
                return
            if len(text) > MAX_MESSAGE_LENGTH:
                session.send(
                    MsgType.ERROR,
                    {"message": f"Announcement exceeds {MAX_MESSAGE_LENGTH} character limit."},
                )
                return
            self.storage.record_audit(session.nickname, "announce", "*", text)
            self.log(f"ADMIN ANNOUNCE ({session.nickname}): {text}")
            self._broadcast_system(
                f"[Announcement from {session.nickname}] {text}", level="admin"
            )

        elif action == "list_bans":
            session.send(MsgType.BAN_LIST, {"bans": self.ban_manager.list_bans()})

        elif action == "list_audit":
            session.send(MsgType.AUDIT_LOG, {"entries": self.storage.list_audit()})

        else:
            session.send(MsgType.ERROR, {"message": f"Unknown admin action: {action}"})

    def _send_ban_list_to_admins(self) -> None:
        bans = self.ban_manager.list_bans()
        with self._lock:
            admins = [c for c in self.clients.values() if c.role == "admin"]
        for admin in admins:
            admin.send(MsgType.BAN_LIST, {"bans": bans})

    def _broadcast_presence(self) -> None:
        with self._lock:
            targets = list(self.clients.values())
            rooms_snapshot = list(self.rooms)
            users_public = [c.to_public_dict(include_ip=False) for c in targets]
            users_admin = [c.to_public_dict(include_ip=True) for c in targets]
        for client in targets:
            users_payload = users_admin if client.role == "admin" else users_public
            client.send(
                MsgType.PRESENCE, {"users": users_payload, "rooms": rooms_snapshot}
            )

    def _broadcast_system(
        self, text: str, room: str | None = None, level: str = "info"
    ) -> None:
        payload = {
            "text": text,
            "room": room,
            "level": level,
            "ts": utc_now_ms(),
            "iso_ts": utc_iso_now(),
            "timestamp": local_time_str(),
        }
        with self._lock:
            targets = list(self.clients.values())
        for client in targets:
            client.send(MsgType.SYSTEM_MSG, payload)

"""Per-client session state, non-blocking writer queue, keepalive, and rate limiting."""

from __future__ import annotations

import queue
import select
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from shared.config import (
    CLIENT_SEND_QUEUE_MAX_BYTES,
    CLIENT_SEND_QUEUE_SIZE,
    CLIENT_SEND_TIMEOUT,
    RATE_LIMIT_BURST,
    RATE_LIMIT_REFILL_PER_SEC,
)
from shared.protocol import ProtocolError, encode_frame, iso_now, send_frame


def enable_tcp_keepalive(sock: socket.socket) -> None:
    """Enable OS-level TCP keepalive probes and a sensible send buffer."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        return

    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
    except OSError:
        pass

    if sys.platform.startswith("win"):
        ioctl = getattr(sock, "ioctl", None)
        sio_ka = getattr(socket, "SIO_KEEPALIVE_VALS", None)
        if ioctl is not None and sio_ka is not None:
            try:
                ioctl(sio_ka, (1, 15000, 5000))
            except OSError:
                pass
    else:
        for opt_name, val in (
            ("TCP_KEEPIDLE", 15),
            ("TCP_KEEPINTVL", 5),
            ("TCP_KEEPCNT", 3),
        ):
            opt = getattr(socket, opt_name, None)
            if opt is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, opt, val)
                except OSError:
                    pass


@dataclass
class ClientSession:
    """Represents a connected and authenticated TCP client with bounded async writes."""

    sock: socket.socket
    addr: tuple[str, int]
    nickname: str
    role: str = "user"
    avatar_color: str = "#0084FF"
    joined_rooms: set[str] = field(default_factory=set)
    connected_at: str = field(default_factory=iso_now)
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    terminated_by_admin: bool = False

    last_activity: float = field(default_factory=time.monotonic)
    _send_queue: queue.Queue[bytes | None] = field(
        default_factory=lambda: queue.Queue(maxsize=CLIENT_SEND_QUEUE_SIZE)
    )
    _queued_bytes: int = 0
    _queue_lock: threading.Lock = field(default_factory=threading.Lock)
    _writer_thread: threading.Thread | None = None
    _closed: bool = False
    _tokens: float = float(RATE_LIMIT_BURST)
    _last_refill: float = field(default_factory=time.monotonic)
    _rate_lock: threading.Lock = field(default_factory=threading.Lock)

    def start_writer(self) -> None:
        """Start the dedicated non-blocking outbound writer thread for this session."""
        if self._writer_thread is not None or self._closed:
            return
        self._writer_thread = threading.Thread(
            target=self._writer_loop,
            name=f"Writer-{self.nickname}",
            daemon=True,
        )
        self._writer_thread.start()

    def touch(self) -> None:
        """Record recent socket activity for idle-timeout tracking."""
        self.last_activity = time.monotonic()

    def allow_frame(self) -> bool:
        """Token-bucket rate limiter per client connection."""
        now = time.monotonic()
        with self._rate_lock:
            elapsed = max(0.0, now - self._last_refill)
            self._last_refill = now
            self._tokens = min(
                float(RATE_LIMIT_BURST),
                self._tokens + elapsed * RATE_LIMIT_REFILL_PER_SEC,
            )
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            return False

    def send_sync(self, msg_type: str, payload: dict[str, Any] | None = None) -> bool:
        """Send one frame synchronously (used for AUTH_OK / KICKED / BANNED)."""
        if self._closed:
            return False
        with self.send_lock:
            try:
                send_frame(self.sock, msg_type, payload)
                return True
            except (OSError, ProtocolError):
                return False

    def send(self, msg_type: str, payload: dict[str, Any] | None = None) -> bool:
        """Enqueue a pre-encoded frame, disconnecting slow consumers if byte/frame budget overflows."""
        if self._closed:
            return False
        if self._writer_thread is None:
            return self.send_sync(msg_type, payload)
        try:
            frame = encode_frame(msg_type, payload)
        except ProtocolError:
            return False
        frame_len = len(frame)
        with self._queue_lock:
            if self._queued_bytes + frame_len > CLIENT_SEND_QUEUE_MAX_BYTES:
                self.close()
                return False
            try:
                self._send_queue.put_nowait(frame)
                self._queued_bytes += frame_len
                return True
            except queue.Full:
                self.close()
                return False

    def send_chunk_paced(
        self,
        msg_type: str,
        payload: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> bool:
        """Send a streaming file chunk while leaving >=50% queue headroom for chat & PING/PONG."""
        deadline = time.monotonic() + timeout
        half_bytes = CLIENT_SEND_QUEUE_MAX_BYTES // 2
        half_frames = max(4, CLIENT_SEND_QUEUE_SIZE // 2)
        while not self._closed:
            with self._queue_lock:
                if (
                    self._queued_bytes <= half_bytes
                    and self._send_queue.qsize() < half_frames
                ):
                    break
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return self.send(msg_type, payload)

    def _writer_loop(self) -> None:
        while not self._closed:
            try:
                frame = self._send_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if frame is None:
                break
            with self._queue_lock:
                self._queued_bytes = max(0, self._queued_bytes - len(frame))
            try:
                deadline = time.monotonic() + CLIENT_SEND_TIMEOUT
                view = memoryview(frame)
                sent = 0
                while sent < len(frame) and not self._closed:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.close()
                        return
                    _, writable, _ = select.select([], [self.sock], [], remaining)
                    if not writable:
                        self.close()
                        return
                    with self.send_lock:
                        n = self.sock.send(view[sent:])
                    if n <= 0:
                        self.close()
                        return
                    sent += n
            except (OSError, ValueError):
                self.close()
                break

    def close(self) -> None:
        """Close the underlying TCP socket and stop the writer thread cleanly."""
        if self._closed:
            return
        self._closed = True
        try:
            self._send_queue.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def to_public_dict(self, include_ip: bool = False) -> dict[str, Any]:
        """Serialize public presence metadata; omit IP unless recipient is admin."""
        data: dict[str, Any] = {
            "nickname": self.nickname,
            "role": self.role,
            "avatar_color": self.avatar_color,
        }
        if include_ip:
            data["ip"] = self.addr[0]
        return data

"""Length-prefixed JSON wire protocol over raw TCP sockets.

Frame layout:
    +--------------------+-----------------------------------+
    | 4-byte uint32 (!I) | UTF-8 JSON payload (N bytes)      |
    +--------------------+-----------------------------------+

Every message JSON object has the form:
    {"type": "<MsgType>", "payload": {...}}
"""

from __future__ import annotations

import json
import socket
import struct
import time
from datetime import datetime, timezone
from typing import Any

from shared.config import MAX_FRAME_SIZE

HEADER_FORMAT = "!I"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)


class MsgType:
    """Protocol message type constants."""

    # Client -> Server
    AUTH = "AUTH"
    ROOM_MSG = "ROOM_MSG"
    DM_MSG = "DM_MSG"
    FILE_MSG = "FILE_MSG"
    FILE_GET = "FILE_GET"
    FILE_BEGIN = "FILE_BEGIN"
    FILE_CHUNK = "FILE_CHUNK"
    FILE_END = "FILE_END"
    FILE_ABORT = "FILE_ABORT"
    FILE_PROGRESS = "FILE_PROGRESS"
    HISTORY_GET = "HISTORY_GET"
    TYPING = "TYPING"
    REACT = "REACT"
    CREATE_ROOM = "CREATE_ROOM"
    JOIN_ROOM = "JOIN_ROOM"
    PING = "PING"
    ADMIN_CMD = "ADMIN_CMD"

    # Server -> Client
    AUTH_OK = "AUTH_OK"
    AUTH_ERROR = "AUTH_ERROR"
    FILE_DATA = "FILE_DATA"
    HISTORY_DATA = "HISTORY_DATA"
    SYSTEM_MSG = "SYSTEM_MSG"
    PRESENCE = "PRESENCE"
    REACT_UPDATE = "REACT_UPDATE"
    PONG = "PONG"
    KICKED = "KICKED"
    BANNED = "BANNED"
    BAN_LIST = "BAN_LIST"
    AUDIT_LOG = "AUDIT_LOG"
    ERROR = "ERROR"


class ProtocolError(Exception):
    """Raised when a malformed or oversized TCP frame is encountered."""


def utc_now_ms() -> int:
    """Return current UTC timestamp in epoch milliseconds."""
    return int(time.time() * 1000)


def utc_iso_now() -> str:
    """Return UTC ISO-8601 timestamp string ending with 'Z'."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def local_time_str() -> str:
    """Return local HH:MM timestamp for backward-compatible message display."""
    return datetime.now().strftime("%H:%M")


def hms_time_str() -> str:
    """Return local HH:MM:SS timestamp for logs and inspector telemetry."""
    return datetime.now().strftime("%H:%M:%S")


def iso_now() -> str:
    """Return ISO-8601 timestamp string."""
    return datetime.now().isoformat(timespec="seconds")


def format_bytes(num_bytes: int) -> str:
    """Format byte counts into human-readable units."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def encode_frame(msg_type: str, payload: dict[str, Any] | None = None) -> bytes:
    """Serialize a message into a 4-byte length-prefixed UTF-8 JSON frame."""
    envelope = {
        "type": str(msg_type),
        "payload": payload if payload is not None else {},
    }
    body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_FRAME_SIZE:
        raise ProtocolError(
            f"Frame size {len(body)} bytes exceeds limit of {MAX_FRAME_SIZE} bytes"
        )
    return struct.pack(HEADER_FORMAT, len(body)) + body


def send_frame(
    sock: socket.socket, msg_type: str, payload: dict[str, Any] | None = None
) -> int:
    """Encode and transmit a complete frame over a TCP socket.

    Returns the exact wire byte count sent (4 + payload length).
    """
    frame = encode_frame(msg_type, payload)
    sock.sendall(frame)
    return len(frame)


def recv_exact(sock: socket.socket, num_bytes: int) -> bytes | None:
    """Read exactly `num_bytes` from a TCP stream.

    Returns:
        `None` if the peer closed the connection cleanly before any bytes arrived.
        `bytes` of length `num_bytes` otherwise.

    Raises:
        ConnectionError: If the peer closes mid-frame or resets the socket.
    """
    chunks: list[bytes] = []
    received = 0
    while received < num_bytes:
        chunk = sock.recv(num_bytes - received)
        if not chunk:
            if received == 0:
                return None
            raise ConnectionError("TCP stream closed mid-frame")
        chunks.append(chunk)
        received += len(chunk)
    return b"".join(chunks)


def recv_frame(sock: socket.socket) -> tuple[dict[str, Any] | None, int]:
    """Receive and decode one length-prefixed JSON frame from a TCP socket.

    Returns:
        `(message_dict, total_wire_bytes)` or `(None, 0)` on clean EOF.
    """
    header = recv_exact(sock, HEADER_SIZE)
    if header is None:
        return None, 0

    (body_len,) = struct.unpack(HEADER_FORMAT, header)
    if body_len <= 0 or body_len > MAX_FRAME_SIZE:
        raise ProtocolError(f"Invalid frame length: {body_len}")

    body = recv_exact(sock, body_len)
    if body is None:
        raise ConnectionError("TCP stream closed before frame body")

    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"Malformed JSON frame: {exc}") from exc

    if not isinstance(data, dict) or "type" not in data or not isinstance(data.get("payload"), dict):
        raise ProtocolError("Frame must be a JSON object containing 'type' and 'payload' dict")

    return data, HEADER_SIZE + body_len

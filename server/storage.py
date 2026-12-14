"""SQLite + disk-backed persistence (with optional in-memory mode) for TCP Messenger."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from shared.config import DB_FILE, MAX_HISTORY_PER_ROOM, NICK_CLAIM_TTL_DAYS, UPLOADS_DIR
from shared.protocol import utc_iso_now, utc_now_ms

FILE_ID_PATTERN = re.compile(r"^[a-fA-F0-9]{8,64}$")


def canonical_dm_key(user_a: str, user_b: str) -> str:
    """Return a deterministic case-insensitive key for a 1-on-1 DM pair."""
    a, b = sorted((user_a.strip().lower(), user_b.strip().lower()))
    return f"{a}|{b}"


class ChatStorage:
    """Thread-safe storage for rooms, messages, reactions, uploads, and admin audit logs."""

    def __init__(
        self,
        db_path: Path | str = DB_FILE,
        uploads_dir: Path | str = UPLOADS_DIR,
        persist: bool = True,
    ) -> None:
        self.persist = persist
        self.db_path = Path(db_path)
        self.uploads_dir = Path(uploads_dir)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

        # In-memory fallback structures (used when persist=False)
        self._mem_rooms: list[str] = []
        self._mem_messages: dict[str, dict[str, Any]] = {}
        self._mem_conv_order: dict[tuple[str, str], list[str]] = {}
        self._mem_uploads: dict[str, bytes] = {}
        self._mem_audit: list[dict[str, Any]] = []
        self._mem_claims: dict[str, dict[str, Any]] = {}

        if self.persist:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._init_schema()

    def _init_schema(self) -> None:
        assert self._conn is not None
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS rooms (
                    name TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    msg_id TEXT PRIMARY KEY,
                    conv_type TEXT NOT NULL,
                    conv_key TEXT NOT NULL,
                    room TEXT,
                    sender TEXT NOT NULL,
                    recipient TEXT,
                    role TEXT NOT NULL,
                    avatar_color TEXT NOT NULL,
                    text TEXT,
                    ts INTEGER NOT NULL,
                    iso_ts TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    filename TEXT,
                    file_id TEXT,
                    file_size INTEGER,
                    mime_type TEXT,
                    thumb_b64 TEXT,
                    caption TEXT,
                    reply_to_json TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_messages_conv_ts
                    ON messages(conv_type, conv_key, ts);

                CREATE TABLE IF NOT EXISTS reactions (
                    msg_id TEXT NOT NULL,
                    emoji TEXT NOT NULL,
                    nickname TEXT NOT NULL,
                    PRIMARY KEY (msg_id, emoji, nickname)
                );

                CREATE TABLE IF NOT EXISTS admin_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    iso_ts TEXT NOT NULL,
                    admin TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL,
                    reason TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS nick_claims (
                    nick_lower TEXT PRIMARY KEY,
                    nickname TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    last_seen INTEGER NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    # ------------------------------------------------------------------
    # Rooms
    # ------------------------------------------------------------------

    def ensure_default_rooms(self, default_rooms: list[str]) -> None:
        for room in default_rooms:
            self.create_room(room)

    def list_rooms(self) -> list[str]:
        with self._lock:
            if not self.persist:
                return list(self._mem_rooms)
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT name FROM rooms ORDER BY rowid ASC"
            ).fetchall()
            return [str(r["name"]) for r in rows]

    def create_room(self, room: str) -> bool:
        clean = room.strip()
        with self._lock:
            existing = self.list_rooms()
            if any(r.lower() == clean.lower() for r in existing):
                return False
            if not self.persist:
                self._mem_rooms.append(clean)
                return True
            assert self._conn is not None
            self._conn.execute(
                "INSERT OR IGNORE INTO rooms(name, created_at) VALUES (?, ?)",
                (clean, utc_now_ms()),
            )
            self._conn.commit()
            return True

    # ------------------------------------------------------------------
    # Messages & History
    # ------------------------------------------------------------------

    @staticmethod
    def _strip_inline_file_bytes(record: dict[str, Any]) -> dict[str, Any]:
        """Return a history-safe copy of a message without raw base64 file bytes."""
        clean = {k: v for k, v in record.items() if k != "data_b64"}
        return clean

    def save_message(self, conv_type: str, conv_key: str, record: dict[str, Any]) -> None:
        clean = self._strip_inline_file_bytes(record)
        msg_id = str(clean["msg_id"])
        sender = str(clean.get("sender") or clean.get("from", ""))
        recipient = clean.get("to") or (
            clean.get("target") if conv_type == "dm" else None
        )
        room = clean.get("room") or (
            clean.get("target") if conv_type == "room" else None
        )
        reply_json = (
            json.dumps(clean["reply_to"], ensure_ascii=False)
            if clean.get("reply_to")
            else None
        )

        with self._lock:
            if not self.persist:
                stored = {
                    **clean,
                    "_conv_type": conv_type,
                    "_conv_key": conv_key,
                    "reactions": {
                        k: list(v) for k, v in clean.get("reactions", {}).items()
                    },
                }
                self._mem_messages[msg_id] = stored
                order = self._mem_conv_order.setdefault((conv_type, conv_key), [])
                order.append(msg_id)
                if len(order) > MAX_HISTORY_PER_ROOM * 5:
                    removed = order.pop(0)
                    self._mem_messages.pop(removed, None)
                return

            assert self._conn is not None
            self._conn.execute(
                """
                INSERT OR REPLACE INTO messages (
                    msg_id, conv_type, conv_key, room, sender, recipient, role,
                    avatar_color, text, ts, iso_ts, timestamp, filename, file_id,
                    file_size, mime_type, thumb_b64, caption, reply_to_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    conv_type,
                    conv_key,
                    room,
                    sender,
                    recipient,
                    clean.get("role", "user"),
                    clean.get("avatar_color", "#0084FF"),
                    clean.get("text"),
                    int(clean.get("ts", utc_now_ms())),
                    str(clean.get("iso_ts", utc_iso_now())),
                    str(clean.get("timestamp", "")),
                    clean.get("filename"),
                    clean.get("file_id"),
                    clean.get("file_size"),
                    clean.get("mime_type"),
                    clean.get("thumb_b64"),
                    clean.get("caption"),
                    reply_json,
                ),
            )
            self._conn.commit()

    def _row_to_message(self, row: sqlite3.Row) -> dict[str, Any]:
        assert self._conn is not None
        msg_id = str(row["msg_id"])
        rx_rows = self._conn.execute(
            "SELECT emoji, nickname FROM reactions WHERE msg_id = ? ORDER BY rowid ASC",
            (msg_id,),
        ).fetchall()
        reactions: dict[str, list[str]] = {}
        for rx in rx_rows:
            reactions.setdefault(str(rx["emoji"]), []).append(str(rx["nickname"]))

        conv_type = str(row["conv_type"])
        if row["filename"]:
            msg: dict[str, Any] = {
                "msg_id": msg_id,
                "target_type": conv_type,
                "target": row["room"] if conv_type == "room" else row["recipient"],
                "sender": row["sender"],
                "role": row["role"],
                "avatar_color": row["avatar_color"],
                "filename": row["filename"],
                "file_id": row["file_id"],
                "file_size": row["file_size"],
                "mime_type": row["mime_type"],
                "thumb_b64": row["thumb_b64"],
                "caption": row["caption"] or "",
                "ts": row["ts"],
                "iso_ts": row["iso_ts"],
                "timestamp": row["timestamp"],
                "reactions": reactions,
            }
        elif conv_type == "dm":
            msg = {
                "msg_id": msg_id,
                "from": row["sender"],
                "to": row["recipient"],
                "role": row["role"],
                "avatar_color": row["avatar_color"],
                "text": row["text"] or "",
                "ts": row["ts"],
                "iso_ts": row["iso_ts"],
                "timestamp": row["timestamp"],
                "reactions": reactions,
            }
        else:
            msg = {
                "msg_id": msg_id,
                "room": row["room"],
                "sender": row["sender"],
                "role": row["role"],
                "avatar_color": row["avatar_color"],
                "text": row["text"] or "",
                "ts": row["ts"],
                "iso_ts": row["iso_ts"],
                "timestamp": row["timestamp"],
                "reactions": reactions,
            }

        if row["reply_to_json"]:
            try:
                msg["reply_to"] = json.loads(str(row["reply_to_json"]))
            except json.JSONDecodeError:
                pass
        return msg

    def get_history_page(
        self,
        conv_type: str,
        conv_key: str,
        limit: int = MAX_HISTORY_PER_ROOM,
        before_ts: int | None = None,
        before_rowid: int | None = None,
    ) -> tuple[list[dict[str, Any]], bool, dict[str, int] | None]:
        """Return (messages_asc, has_more, next_cursor) using (ts, rowid) cursor."""
        with self._lock:
            if not self.persist:
                items = self.get_history(
                    conv_type, conv_key, limit=limit + 1, before_ts=before_ts
                )
                has_more = len(items) > limit
                page = items[-limit:] if has_more else items
                cursor = (
                    {"before_ts": int(page[0]["ts"]), "before_rowid": 0}
                    if page and has_more
                    else None
                )
                return page, has_more, cursor

            assert self._conn is not None
            clauses = ["conv_type = ?", "conv_key = ?"]
            params: list[Any] = [conv_type, conv_key]
            if before_ts is not None:
                if before_rowid is not None:
                    clauses.append("(ts < ? OR (ts = ? AND rowid < ?))")
                    params.extend([int(before_ts), int(before_ts), int(before_rowid)])
                else:
                    clauses.append("ts < ?")
                    params.append(int(before_ts))
            params.append(int(limit) + 1)

            sql = (
                f"SELECT rowid AS _rowid, * FROM messages WHERE {' AND '.join(clauses)} "
                "ORDER BY ts DESC, rowid DESC LIMIT ?"
            )
            rows = self._conn.execute(sql, params).fetchall()
            has_more = len(rows) > limit
            trimmed = list(reversed(rows[:limit]))
            messages = [self._row_to_message(r) for r in trimmed]
            cursor = None
            if has_more and trimmed:
                cursor = {
                    "before_ts": int(trimmed[0]["ts"]),
                    "before_rowid": int(trimmed[0]["_rowid"]),
                }
            return messages, has_more, cursor

    def get_history(
        self,
        conv_type: str,
        conv_key: str,
        limit: int = MAX_HISTORY_PER_ROOM,
        before_ts: int | None = None,
        since_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if not self.persist:
                ids = self._mem_conv_order.get((conv_type, conv_key), [])
                items = [
                    {
                        k: v
                        for k, v in self._mem_messages[mid].items()
                        if not k.startswith("_")
                    }
                    for mid in ids
                    if mid in self._mem_messages
                ]
                if before_ts is not None:
                    items = [m for m in items if int(m.get("ts", 0)) < before_ts]
                if since_ts is not None:
                    items = [m for m in items if int(m.get("ts", 0)) > since_ts]
                return items[-limit:]

            assert self._conn is not None
            clauses = ["conv_type = ?", "conv_key = ?"]
            params: list[Any] = [conv_type, conv_key]
            if before_ts is not None:
                clauses.append("ts < ?")
                params.append(int(before_ts))
            if since_ts is not None:
                clauses.append("ts > ?")
                params.append(int(since_ts))
            params.append(int(limit))

            sql = (
                f"SELECT * FROM messages WHERE {' AND '.join(clauses)} "
                "ORDER BY ts DESC, rowid DESC LIMIT ?"
            )
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_message(r) for r in reversed(rows)]

    def get_room_history(
        self,
        room: str,
        limit: int = MAX_HISTORY_PER_ROOM,
        before_ts: int | None = None,
        since_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        return self.get_history(
            "room", room.strip().lower(), limit=limit, before_ts=before_ts, since_ts=since_ts
        )

    def get_dm_history(
        self,
        user_a: str,
        user_b: str,
        limit: int = MAX_HISTORY_PER_ROOM,
        before_ts: int | None = None,
        since_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        return self.get_history(
            "dm",
            canonical_dm_key(user_a, user_b),
            limit=limit,
            before_ts=before_ts,
            since_ts=since_ts,
        )

    def get_missed_dms_for_user(
        self, nickname: str, since_ts: int, limit: int = MAX_HISTORY_PER_ROOM
    ) -> dict[str, list[dict[str, Any]]]:
        """Return missed DM messages keyed by peer nickname where ts > since_ts."""
        nick_lower = nickname.strip().lower()
        grouped: dict[str, list[dict[str, Any]]] = {}
        with self._lock:
            if not self.persist:
                for (ctype, _ckey), ids in self._mem_conv_order.items():
                    if ctype != "dm":
                        continue
                    for mid in ids:
                        m = self._mem_messages.get(mid)
                        if not m or int(m.get("ts", 0)) <= since_ts:
                            continue
                        sender = str(m.get("sender") or m.get("from", ""))
                        recipient = str(m.get("to") or m.get("target", ""))
                        if nick_lower not in (sender.lower(), recipient.lower()):
                            continue
                        peer = recipient if sender.lower() == nick_lower else sender
                        clean = {k: v for k, v in m.items() if not k.startswith("_")}
                        grouped.setdefault(peer, []).append(clean)
                return {p: msgs[-limit:] for p, msgs in grouped.items()}

            assert self._conn is not None
            rows = self._conn.execute(
                """
                SELECT * FROM messages
                WHERE conv_type = 'dm' AND ts > ?
                  AND (LOWER(sender) = ? OR LOWER(recipient) = ?)
                ORDER BY ts ASC, rowid ASC
                """,
                (int(since_ts), nick_lower, nick_lower),
            ).fetchall()
            for r in rows:
                msg = self._row_to_message(r)
                sender = str(msg.get("sender") or msg.get("from", ""))
                recipient = str(msg.get("to") or msg.get("target", ""))
                peer = recipient if sender.lower() == nick_lower else sender
                grouped.setdefault(peer, []).append(msg)
            return {p: msgs[-limit:] for p, msgs in grouped.items()}

    def get_message_meta(self, msg_id: str) -> dict[str, Any] | None:
        with self._lock:
            if not self.persist:
                m = self._mem_messages.get(msg_id)
                if not m:
                    return None
                conv_type = m["_conv_type"]
                target = m.get("room") or m.get("target") or m.get("to")
                participants = None
                if conv_type == "dm":
                    s = str(m.get("sender") or m.get("from", "")).lower()
                    r = str(m.get("to") or m.get("target", "")).lower()
                    participants = {s, r}
                return {
                    "conv_type": conv_type,
                    "target": target,
                    "participants": participants,
                }

            assert self._conn is not None
            row = self._conn.execute(
                "SELECT conv_type, room, sender, recipient FROM messages WHERE msg_id = ?",
                (msg_id,),
            ).fetchone()
            if row is None:
                return None
            conv_type = str(row["conv_type"])
            target = row["room"] if conv_type == "room" else row["recipient"]
            participants = None
            if conv_type == "dm":
                participants = {
                    str(row["sender"]).lower(),
                    str(row["recipient"]).lower(),
                }
            return {
                "conv_type": conv_type,
                "target": target,
                "participants": participants,
            }

    def toggle_reaction(
        self, msg_id: str, nickname: str, emoji: str
    ) -> dict[str, list[str]] | None:
        with self._lock:
            if not self.persist:
                m = self._mem_messages.get(msg_id)
                if m is None:
                    return None
                reactions: dict[str, list[str]] = m.setdefault("reactions", {})
                reactors = reactions.setdefault(emoji, [])
                if nickname in reactors:
                    reactors.remove(nickname)
                    if not reactors:
                        del reactions[emoji]
                else:
                    reactors.append(nickname)
                return {k: list(v) for k, v in reactions.items()}

            assert self._conn is not None
            exists = self._conn.execute(
                "SELECT 1 FROM messages WHERE msg_id = ?", (msg_id,)
            ).fetchone()
            if exists is None:
                return None

            row = self._conn.execute(
                "SELECT 1 FROM reactions WHERE msg_id = ? AND emoji = ? AND nickname = ?",
                (msg_id, emoji, nickname),
            ).fetchone()
            if row is not None:
                self._conn.execute(
                    "DELETE FROM reactions WHERE msg_id = ? AND emoji = ? AND nickname = ?",
                    (msg_id, emoji, nickname),
                )
            else:
                self._conn.execute(
                    "INSERT INTO reactions(msg_id, emoji, nickname) VALUES (?, ?, ?)",
                    (msg_id, emoji, nickname),
                )
            self._conn.commit()

            rx_rows = self._conn.execute(
                "SELECT emoji, nickname FROM reactions WHERE msg_id = ? ORDER BY rowid ASC",
                (msg_id,),
            ).fetchall()
            reactions = {}
            for rx in rx_rows:
                reactions.setdefault(str(rx["emoji"]), []).append(str(rx["nickname"]))
            return reactions

    # ------------------------------------------------------------------
    # Disk-Backed Uploads
    # ------------------------------------------------------------------

    def get_partial_path(self, upload_id: str) -> Path:
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_-]", "", upload_id)[:64] or uuid.uuid4().hex
        return self.uploads_dir / f".part_{safe}_{uuid.uuid4().hex[:8]}"

    def finalize_partial_upload(
        self, tmp_path: Path, file_id: str | None = None
    ) -> str:
        fid = file_id or uuid.uuid4().hex
        if not FILE_ID_PATTERN.match(fid):
            fid = uuid.uuid4().hex
        with self._lock:
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            dest = self.uploads_dir / fid
            os.replace(tmp_path, dest)
            return fid

    @staticmethod
    def remove_partial(tmp_path: Path | None) -> None:
        if tmp_path is None:
            return
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass

    def get_upload_path(self, file_id: str) -> Path | None:
        if not FILE_ID_PATTERN.match(file_id):
            return None
        path = self.uploads_dir / file_id
        return path if path.is_file() else None

    def save_upload(self, raw_bytes: bytes, file_id: str | None = None) -> str:
        fid = file_id or uuid.uuid4().hex
        if not FILE_ID_PATTERN.match(fid):
            fid = uuid.uuid4().hex
        with self._lock:
            if not self.persist:
                self._mem_uploads[fid] = raw_bytes
                return fid
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            (self.uploads_dir / fid).write_bytes(raw_bytes)
            return fid

    def read_upload(self, file_id: str) -> bytes | None:
        if not FILE_ID_PATTERN.match(file_id):
            return None
        with self._lock:
            if not self.persist and file_id in self._mem_uploads:
                return self._mem_uploads.get(file_id)
            path = self.uploads_dir / file_id
            if not path.is_file():
                return None
            return path.read_bytes()

    def cleanup_orphan_uploads(self, retention_days: int | None = None) -> int:
        """Remove unreferenced upload files (and optionally files older than retention_days)."""
        if not self.persist or not self.uploads_dir.is_dir():
            return 0
        removed = 0
        now = time.time()
        with self._lock:
            assert self._conn is not None
            referenced = {
                str(r["file_id"])
                for r in self._conn.execute(
                    "SELECT DISTINCT file_id FROM messages WHERE file_id IS NOT NULL"
                ).fetchall()
            }
            if retention_days is not None and retention_days > 0:
                cutoff_ms = utc_now_ms() - retention_days * 86400 * 1000
                self._conn.execute(
                    "DELETE FROM messages WHERE ts < ? AND file_id IS NOT NULL",
                    (cutoff_ms,),
                )
                self._conn.commit()
                referenced = {
                    str(r["file_id"])
                    for r in self._conn.execute(
                        "SELECT DISTINCT file_id FROM messages WHERE file_id IS NOT NULL"
                    ).fetchall()
                }
            for p in self.uploads_dir.iterdir():
                if not p.is_file():
                    continue
                if p.name.startswith(".part_"):
                    if (now - p.stat().st_mtime) > 60.0:
                        try:
                            p.unlink()
                            removed += 1
                        except OSError:
                            pass
                    continue
                if p.name not in referenced or (
                    retention_days is not None
                    and retention_days > 0
                    and (now - p.stat().st_mtime) > retention_days * 86400
                ):
                    try:
                        p.unlink()
                        removed += 1
                    except OSError:
                        pass
        return removed

    def get_file_record(self, file_id: str) -> dict[str, Any] | None:
        if not FILE_ID_PATTERN.match(file_id):
            return None
        with self._lock:
            if not self.persist:
                for m in self._mem_messages.values():
                    if m.get("file_id") == file_id:
                        return {
                            "file_id": file_id,
                            "filename": m.get("filename", "attachment"),
                            "mime_type": m.get("mime_type", "application/octet-stream"),
                            "file_size": m.get("file_size", 0),
                        }
                return None
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT filename, mime_type, file_size FROM messages WHERE file_id = ? LIMIT 1",
                (file_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "file_id": file_id,
                "filename": row["filename"] or "attachment",
                "mime_type": row["mime_type"] or "application/octet-stream",
                "file_size": row["file_size"] or 0,
            }

    # ------------------------------------------------------------------
    # Admin Audit Log
    # ------------------------------------------------------------------

    def record_audit(
        self, admin: str, action: str, target: str, reason: str = ""
    ) -> None:
        ts = utc_now_ms()
        iso_ts = utc_iso_now()
        with self._lock:
            if not self.persist:
                self._mem_audit.append(
                    {
                        "ts": ts,
                        "iso_ts": iso_ts,
                        "admin": admin,
                        "action": action,
                        "target": target,
                        "reason": reason,
                    }
                )
                return
            assert self._conn is not None
            self._conn.execute(
                "INSERT INTO admin_audit(ts, iso_ts, admin, action, target, reason) VALUES (?, ?, ?, ?, ?, ?)",
                (ts, iso_ts, admin, action, target, reason),
            )
            self._conn.commit()

    def list_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if not self.persist:
                return list(reversed(self._mem_audit[-limit:]))
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT ts, iso_ts, admin, action, target, reason FROM admin_audit ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Nickname Claims (resume_token)
    # ------------------------------------------------------------------

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def verify_or_claim_nickname(
        self,
        nickname: str,
        resume_token: str | None = None,
        ttl_days: int = NICK_CLAIM_TTL_DAYS,
    ) -> tuple[bool, str]:
        """Verify an existing nickname claim or issue a new resume_token if unclaimed/expired."""
        nick_lower = nickname.strip().lower()
        now_ms = utc_now_ms()
        ttl_ms = max(1, ttl_days) * 86400 * 1000

        with self._lock:
            if not self.persist:
                claim = self._mem_claims.get(nick_lower)
                if claim is None or (now_ms - int(claim["last_seen"])) > ttl_ms:
                    new_tok = secrets.token_urlsafe(24)
                    self._mem_claims[nick_lower] = {
                        "nickname": nickname.strip(),
                        "token_hash": self._hash_token(new_tok),
                        "last_seen": now_ms,
                    }
                    return True, new_tok
                if (
                    isinstance(resume_token, str)
                    and resume_token
                    and hmac.compare_digest(
                        self._hash_token(resume_token), claim["token_hash"]
                    )
                ):
                    claim["last_seen"] = now_ms
                    return True, resume_token
                return False, ""

            assert self._conn is not None
            row = self._conn.execute(
                "SELECT token_hash, last_seen FROM nick_claims WHERE nick_lower = ?",
                (nick_lower,),
            ).fetchone()
            if row is None or (now_ms - int(row["last_seen"])) > ttl_ms:
                new_tok = secrets.token_urlsafe(24)
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO nick_claims(nick_lower, nickname, token_hash, last_seen)
                    VALUES (?, ?, ?, ?)
                    """,
                    (nick_lower, nickname.strip(), self._hash_token(new_tok), now_ms),
                )
                self._conn.commit()
                return True, new_tok

            if (
                isinstance(resume_token, str)
                and resume_token
                and hmac.compare_digest(
                    self._hash_token(resume_token), str(row["token_hash"])
                )
            ):
                self._conn.execute(
                    "UPDATE nick_claims SET last_seen = ? WHERE nick_lower = ?",
                    (now_ms, nick_lower),
                )
                self._conn.commit()
                return True, resume_token
            return False, ""

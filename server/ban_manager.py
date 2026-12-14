"""Persistent thread-safe ban list manager for TCP Messenger."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from shared.config import BANS_FILE
from shared.protocol import iso_now


class BanManager:
    """Manages persistent user bans stored in JSON format."""

    def __init__(self, bans_file: Path | str = BANS_FILE) -> None:
        self.bans_file = Path(bans_file)
        self._lock = threading.RLock()
        self._bans: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self.bans_file.exists():
                self._bans = {}
                return
            try:
                raw = json.loads(self.bans_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._bans = {str(k).lower(): v for k, v in raw.items() if isinstance(v, dict)}
                else:
                    self._bans = {}
            except (OSError, json.JSONDecodeError):
                self._bans = {}

    def _save(self) -> None:
        self.bans_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._bans, indent=2, ensure_ascii=False)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.bans_file.parent), prefix=".bans_", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_path, self.bans_file)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def is_banned(
        self, nickname: str, ip: str | None = None, check_ip: bool = False
    ) -> dict[str, Any] | None:
        """Return ban entry if nickname (or optionally IP) is banned, else None.

        Note: `check_ip` defaults to False so multiple test/demo clients on 127.0.0.1
        can connect with different nicknames even if one local nickname is banned.
        """
        key = nickname.strip().lower()
        with self._lock:
            if key in self._bans:
                return dict(self._bans[key])
            if check_ip and ip:
                for entry in self._bans.values():
                    if entry.get("ip") == ip:
                        return dict(entry)
        return None

    def ban(
        self,
        nickname: str,
        banned_by: str,
        reason: str = "",
        ip: str | None = None,
    ) -> dict[str, Any]:
        """Add or update a ban entry and persist it to disk."""
        clean_nick = nickname.strip()
        key = clean_nick.lower()
        entry = {
            "nickname": clean_nick,
            "ip": ip,
            "banned_by": banned_by,
            "reason": reason.strip() or "Banned by administrator",
            "timestamp": iso_now(),
        }
        with self._lock:
            self._bans[key] = entry
            self._save()
            return dict(entry)

    def unban(self, nickname: str) -> bool:
        """Remove a ban entry if present and persist changes."""
        key = nickname.strip().lower()
        with self._lock:
            if key not in self._bans:
                return False
            del self._bans[key]
            self._save()
            return True

    def list_bans(self) -> list[dict[str, Any]]:
        """Return a list of all active ban entries sorted by nickname."""
        with self._lock:
            return [dict(v) for _, v in sorted(self._bans.items(), key=lambda kv: kv[0])]

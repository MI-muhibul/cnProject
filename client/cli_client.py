"""Terminal CLI client interoperable with the Messenger GUI clients."""

from __future__ import annotations

import getpass
import json
import shlex
import threading
import time
from pathlib import Path
from typing import Any

from client.tcp_client import TCPClient
from shared.config import CLIENT_PREFS_FILE, DEFAULT_HOST, DEFAULT_PORT, MAX_FILE_SIZE
from shared.protocol import MsgType, format_bytes


class CLIChatClient:
    """Interactive terminal client backed by TCPClient."""

    def __init__(self) -> None:
        self.current_room = "General"
        self.rooms: list[str] = ["General"]
        self.users: list[dict[str, Any]] = []
        self._stop_event = threading.Event()
        self._transfer_lock = threading.Lock()
        self._transfer_cancel: threading.Event | None = None
        self.client = TCPClient(on_event=self._on_event)

    def _on_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == MsgType.ROOM_MSG:
            print(
                f"\r[{payload.get('timestamp')}] #{payload.get('room')} "
                f"{payload.get('sender')}: {payload.get('text')}"
            )
        elif event_type == MsgType.DM_MSG:
            print(
                f"\r[{payload.get('timestamp')}] [DM {payload.get('from')} -> {payload.get('to')}] "
                f"{payload.get('text')}"
            )
        elif event_type == MsgType.FILE_MSG:
            print(
                f"\r[{payload.get('timestamp')}] [FILE in {payload.get('target')}] "
                f"{payload.get('sender')} sent {payload.get('filename')} "
                f"({format_bytes(int(payload.get('file_size', 0)))}) "
                f"[id={payload.get('file_id', '')}]"
            )
        elif event_type == MsgType.SYSTEM_MSG:
            print(f"\r* [{payload.get('timestamp')}] {payload.get('text')}")
        elif event_type == MsgType.PRESENCE:
            self.users = payload.get("users", [])
            self.rooms = payload.get("rooms", self.rooms)
        elif event_type == MsgType.PONG:
            print(f"\r* RTT to server: {payload.get('rtt_ms')} ms")
        elif event_type == MsgType.BAN_LIST:
            bans = payload.get("bans", [])
            if not bans:
                print("\r* Ban list is empty.")
            else:
                print("\r* Banned users:")
                for b in bans:
                    print(f"  - {b.get('nickname')}: {b.get('reason')} (by {b.get('banned_by')})")
        elif event_type == MsgType.KICKED:
            print(f"\r! You were kicked: {payload.get('reason')}")
            self._stop_event.set()
        elif event_type == MsgType.BANNED:
            print(f"\r! You were banned: {payload.get('reason')}")
            self._stop_event.set()
        elif event_type == MsgType.ERROR:
            print(f"\r! Error: {payload.get('message')}")
        elif event_type == "DISCONNECTED":
            print(f"\r! Disconnected: {payload.get('reason')}")
            self._stop_event.set()

    def run(
        self,
        host: str | None = None,
        port: int | None = None,
        nickname: str | None = None,
        is_admin: bool = False,
        password: str | None = None,
    ) -> None:
        host = host or input(f"Server host [{DEFAULT_HOST}]: ").strip() or DEFAULT_HOST
        port_str = str(port) if port is not None else input(f"Server port [{DEFAULT_PORT}]: ").strip()
        port_num = int(port_str) if port_str else DEFAULT_PORT

        nick = nickname or input("Nickname: ").strip()
        if not is_admin and nickname is None:
            adm = input("Login as admin? (y/N): ").strip().lower()
            is_admin = adm in ("y", "yes")
        if is_admin and password is None:
            password = getpass.getpass("Admin password: ")

        saved_token = self._load_resume_token(nick) if not is_admin else None
        ok, result = self.client.connect(
            host=host,
            port=port_num,
            nickname=nick,
            is_admin=is_admin,
            password=password or "",
            resume_token=saved_token,
        )
        if not ok:
            print(f"Failed to connect: {result}")
            return

        assert isinstance(result, dict)
        if result.get("resume_token"):
            self._save_resume_token(self.client.nickname, str(result["resume_token"]))
        self.rooms = result.get("rooms", ["General"])
        self.users = result.get("users", [])
        print(
            f"Connected as {self.client.nickname} ({self.client.role}) to {host}:{port_num}. "
            f"Type /help for commands."
        )

        while not self._stop_event.is_set():
            try:
                line = input(f"#{self.current_room}> ")
            except (EOFError, KeyboardInterrupt):
                break
            if self._stop_event.is_set():
                break
            text = line.strip()
            if not text:
                continue
            if text.startswith("/"):
                if not self._handle_command(text):
                    break
            else:
                self.client.send_room_message(self.current_room, text)

        self.client.disconnect()
        print("Goodbye.")

    @staticmethod
    def _load_resume_token(nickname: str) -> str | None:
        try:
            if CLIENT_PREFS_FILE.is_file():
                data = json.loads(CLIENT_PREFS_FILE.read_text(encoding="utf-8"))
                tokens = data.get("tokens") if isinstance(data, dict) else None
                if isinstance(tokens, dict):
                    tok = tokens.get(nickname.strip().lower())
                    return tok if isinstance(tok, str) else None
        except (OSError, json.JSONDecodeError):
            pass
        return None

    @staticmethod
    def _save_resume_token(nickname: str, token: str) -> None:
        try:
            data: dict[str, Any] = {}
            if CLIENT_PREFS_FILE.is_file():
                loaded = json.loads(CLIENT_PREFS_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
            tokens[nickname.strip().lower()] = token
            data["tokens"] = tokens
            CLIENT_PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
            CLIENT_PREFS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except (OSError, json.JSONDecodeError):
            pass

    def _handle_command(self, cmd_line: str) -> bool:
        parts = cmd_line.split(" ", 2)
        cmd = parts[0].lower()

        if cmd in ("/quit", "/exit"):
            return False
        if cmd == "/help":
            print(
                "Commands: /rooms, /join <room>, /create <room>, /users, "
                "/dm <user> <msg>, /sendfile <path> [caption], /download <file_id> [dest], "
                "/cancel, /ping, /stats, /kick <user> [reason], "
                "/ban <user> [reason], /unban <user>, /bans, /announce <msg>, /quit"
            )
        elif cmd == "/rooms":
            print("Rooms:", ", ".join(f"#{r}" for r in self.rooms))
        elif cmd == "/join" and len(parts) >= 2:
            room = cmd_line.split(" ", 1)[1].strip()
            self.current_room = room
            self.client.join_room(room)
            print(f"Switched to #{room}")
        elif cmd == "/create" and len(parts) >= 2:
            room = cmd_line.split(" ", 1)[1].strip()
            self.client.create_room(room)
            self.current_room = room
        elif cmd == "/users":
            names = [f"{u['nickname']} ({u['role']})" for u in self.users]
            print("Online users:", ", ".join(names))
        elif cmd == "/dm" and len(parts) >= 3:
            self.client.send_dm(parts[1], parts[2])
        elif cmd == "/sendfile":
            self._cmd_sendfile(cmd_line)
        elif cmd == "/download":
            self._cmd_download(cmd_line)
        elif cmd == "/cancel":
            with self._transfer_lock:
                cancel_ev = self._transfer_cancel
            if cancel_ev is not None:
                cancel_ev.set()
                print("Cancelling active transfer...")
            else:
                print("No active file transfer.")
        elif cmd == "/ping":
            self.client.send_ping()
        elif cmd == "/stats":
            s = self.client.get_stats()
            print(
                f"Local={s['local_addr']} Remote={s['remote_addr']} "
                f"TX={s['frames_sent']} frames ({format_bytes(s['bytes_sent'])}) "
                f"RX={s['frames_recv']} frames ({format_bytes(s['bytes_recv'])}) "
                f"RTT={s['last_rtt_ms']} ms"
            )
        elif cmd == "/kick" and len(parts) >= 2:
            self.client.admin_kick(parts[1], parts[2] if len(parts) == 3 else "")
        elif cmd == "/ban" and len(parts) >= 2:
            self.client.admin_ban(parts[1], parts[2] if len(parts) == 3 else "")
        elif cmd == "/unban" and len(parts) >= 2:
            self.client.admin_unban(parts[1])
        elif cmd == "/bans":
            self.client.admin_list_bans()
        elif cmd == "/announce" and len(parts) >= 2:
            self.client.admin_announce(cmd_line.split(" ", 1)[1])
        else:
            print("Unknown command or missing arguments. Type /help.")
        return True

    @staticmethod
    def _format_progress_bar(done: int, total: int, speed_bps: float, label: str) -> str:
        pct = int((done / total) * 100) if total > 0 else 0
        width = 20
        filled = int((pct / 100) * width)
        bar = "#" * filled + "-" * (width - filled)
        return f"\r{label} [{bar}] {pct:3d}% ({format_bytes(int(speed_bps))}/s)"

    def _start_transfer(self, cancel_ev: threading.Event) -> bool:
        with self._transfer_lock:
            if self._transfer_cancel is not None:
                print("Another file transfer is already in progress. Use /cancel first.")
                return False
            self._transfer_cancel = cancel_ev
        return True

    def _finish_transfer(self, cancel_ev: threading.Event) -> None:
        with self._transfer_lock:
            if self._transfer_cancel is cancel_ev:
                self._transfer_cancel = None

    def _cmd_sendfile(self, cmd_line: str) -> None:
        try:
            tokens = shlex.split(cmd_line)
        except ValueError as exc:
            print(f"Invalid arguments: {exc}")
            return
        if len(tokens) < 2:
            print("Usage: /sendfile <path> [caption]")
            return
        path = Path(tokens[1]).expanduser()
        caption = " ".join(tokens[2:]) if len(tokens) > 2 else ""
        if not path.is_file():
            print(f"File not found: {path}")
            return
        size = path.stat().st_size
        if size <= 0:
            print("Cannot send an empty file.")
            return
        if size > MAX_FILE_SIZE:
            print(f"File exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB limit.")
            return

        cancel_ev = threading.Event()
        if not self._start_transfer(cancel_ev):
            return
        room = self.current_room
        last_print = [0.0]

        def _on_progress(sent: int, total: int, speed: float) -> None:
            now = time.monotonic()
            if sent < total and (now - last_print[0]) < 0.1:
                return
            last_print[0] = now
            print(
                self._format_progress_bar(sent, total, speed, f"Uploading {path.name}"),
                end="",
                flush=True,
            )

        def _worker() -> None:
            try:
                ok, err = self.client.send_file_chunked(
                    "room",
                    room,
                    path,
                    caption=caption,
                    on_progress=_on_progress,
                    cancel_event=cancel_ev,
                )
                if ok:
                    print(f"\rUploaded {path.name} ({format_bytes(size)}) to #{room}.")
                else:
                    print(f"\rUpload failed: {err}")
            finally:
                self._finish_transfer(cancel_ev)

        threading.Thread(target=_worker, name="CLIFileUpload", daemon=True).start()

    def _cmd_download(self, cmd_line: str) -> None:
        try:
            tokens = shlex.split(cmd_line)
        except ValueError as exc:
            print(f"Invalid arguments: {exc}")
            return
        if len(tokens) < 2:
            print("Usage: /download <file_id> [dest_path]")
            return
        file_id = tokens[1].strip()
        dest = Path(tokens[2]).expanduser() if len(tokens) >= 3 else Path(f"{file_id}.bin")
        cancel_ev = threading.Event()
        if not self._start_transfer(cancel_ev):
            return
        last_print = [0.0]

        def _on_progress(recvd: int, total: int, speed: float) -> None:
            now = time.monotonic()
            if recvd < total and (now - last_print[0]) < 0.1:
                return
            last_print[0] = now
            print(
                self._format_progress_bar(recvd, total, speed, f"Downloading {file_id[:8]}"),
                end="",
                flush=True,
            )

        def _worker() -> None:
            try:
                ok, err = self.client.download_file(
                    file_id,
                    dest,
                    on_progress=_on_progress,
                    cancel_event=cancel_ev,
                )
                if ok:
                    print(f"\rDownloaded to {dest}.")
                else:
                    print(f"\rDownload failed: {err}")
            finally:
                self._finish_transfer(cancel_ev)

        threading.Thread(target=_worker, name="CLIFileDownload", daemon=True).start()

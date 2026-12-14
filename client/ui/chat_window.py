"""Main PySide6 Cosmos-styled Messenger Window orchestrating Login & 3-column Workspace."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QWidget,
)

from client.tcp_client import TCPClient
from client.ui.animations import fade_in
from client.ui.chat_area import ChatArea
from client.ui.icons import logo_icon
from client.ui.info_panel import InfoPanel
from client.ui.login_view import LoginView
from client.ui.sidebar import ConversationKey, Sidebar
from client.ui.theme import (
    PALETTES,
    build_palette,
    build_qss,
    format_local_msg_time,
    initials_for,
    make_font,
)
from shared.config import AVATAR_COLORS, DEFAULT_HOST, DEFAULT_PORT, MAX_FILE_SIZE
from shared.design_tokens import MOTION, RADII
from shared.protocol import MsgType, format_bytes, local_time_str, utc_now_ms


class _EventBridge(QObject):
    """Thread-safe Qt signal bridge from TCPClient background thread to GUI thread."""

    event_received = Signal(str, dict)
    reconnect_finished = Signal(bool, object)
    transfer_progress = Signal(str, int)
    transfer_finished = Signal(bool, str)


class MessengerApp(QMainWindow):
    """Top-level PySide6 Messenger desktop application."""

    def __init__(
        self,
        default_host: str = DEFAULT_HOST,
        default_port: int = DEFAULT_PORT,
    ) -> None:
        super().__init__()
        self._mode = "light"
        self.setWindowTitle("TCP Messenger — Computer Network Lab")
        self.setWindowIcon(logo_icon(64))
        self.resize(1180, 740)
        self.setMinimumSize(860, 560)

        self._bridge = _EventBridge()
        self._bridge.event_received.connect(self._handle_event)
        self._bridge.reconnect_finished.connect(self._on_reconnect_finished)
        self._bridge.transfer_progress.connect(self._on_transfer_progress)
        self._bridge.transfer_finished.connect(self._on_transfer_finished)
        self.client = TCPClient(
            on_event=lambda ev, pl: self._bridge.event_received.emit(ev, pl)
        )
        self._transfer_active = False
        self._transfer_cancel: threading.Event | None = None

        # Conversation state
        self.rooms: list[str] = ["General"]
        self.users: list[dict[str, Any]] = []
        self.active_conv: ConversationKey = ("room", "General")
        self.conversations: dict[ConversationKey, list[dict[str, Any]]] = {}
        self.unread_counts: dict[ConversationKey, int] = {}
        self.last_previews: dict[ConversationKey, tuple[str, str]] = {}
        self.typing_map: dict[ConversationKey, set[str]] = {}
        self._typing_timers: dict[tuple[ConversationKey, str], QTimer] = {}
        self._pending_file_saves: dict[str, str] = {}
        self._msg_conv_index: dict[str, ConversationKey] = {}
        self._terminated_reason: str | None = None
        self._latest_ts: int = 0
        self._reconnect_attempts: int = 0
        self._is_manual_disconnect: bool = False
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._attempt_auto_reconnect)

        # Root stack
        self.stack = QStackedWidget()
        self.stack.setObjectName("RootApp")
        self.setCentralWidget(self.stack)

        self.login_view = LoginView(
            client=self.client,
            default_host=default_host,
            default_port=default_port,
        )
        self.login_view.authenticated.connect(self._on_authenticated)

        self.workspace = QWidget()
        ws_layout = QHBoxLayout(self.workspace)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(0)

        self.sidebar = Sidebar()
        self.sidebar.conversation_selected.connect(self._select_conversation)
        self.sidebar.create_room_requested.connect(self.client.create_room)
        self.sidebar.theme_toggle_requested.connect(self._toggle_theme)
        self.sidebar.disconnect_requested.connect(self._manual_disconnect)

        self.chat_area = ChatArea()
        self.chat_area.send_text_requested.connect(self._send_text)
        self.chat_area.send_file_requested.connect(self._send_file)
        self.chat_area.typing_changed.connect(self._send_typing)
        self.chat_area.react_requested.connect(self.client.send_reaction)
        self.chat_area.ping_requested.connect(self.client.send_ping)
        self.chat_area.toggle_sidebar_requested.connect(self.sidebar.toggle_animated)
        self.chat_area.toggle_info_requested.connect(self._toggle_info_panel)
        self.chat_area.file_download_requested.connect(self._request_file_download)
        self.chat_area.cancel_transfer_requested.connect(self._cancel_active_transfer)
        self.chat_area.retry_requested.connect(self._retry_failed_message)

        self.info_panel = InfoPanel()
        self.info_panel.start_dm_requested.connect(
            lambda peer: self._select_conversation("dm", peer)
        )
        self.info_panel.ping_requested.connect(self.client.send_ping)
        self.info_panel.admin_kick_requested.connect(self.client.admin_kick)
        self.info_panel.admin_ban_requested.connect(self.client.admin_ban)
        self.info_panel.admin_unban_requested.connect(self.client.admin_unban)
        self.info_panel.admin_announce_requested.connect(self.client.admin_announce)
        self.info_panel.refresh_bans_requested.connect(self.client.admin_list_bans)

        ws_layout.addWidget(self.sidebar)
        ws_layout.addWidget(self.chat_area, 1)
        ws_layout.addWidget(self.info_panel)

        self.stack.addWidget(self.login_view)
        self.stack.addWidget(self.workspace)

        # Periodic timers
        self._stats_timer = QTimer(self)
        self._stats_timer.timeout.connect(self._refresh_stats_tick)
        self._ping_timer = QTimer(self)
        self._ping_timer.timeout.connect(self._ping_tick)

        # Floating non-blocking toast
        self._toast_frame: QFrame | None = None
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._dismiss_toast)

        self._apply_theme("light")

    # ------------------------------------------------------------------
    # Theme & Animations
    # ------------------------------------------------------------------

    def _apply_theme(self, mode: str) -> None:
        self._mode = mode
        app = QApplication.instance()
        if app is not None:
            app.setPalette(build_palette(mode))  # type: ignore[attr-defined]
            app.setStyleSheet(build_qss(mode))  # type: ignore[attr-defined]
        self.login_view.set_theme_mode(mode)
        self.sidebar.set_theme_mode(mode)
        self.chat_area.set_theme_mode(mode)
        self.info_panel.set_theme_mode(mode)

    def _toggle_theme(self) -> None:
        self.setUpdatesEnabled(False)
        try:
            self._apply_theme("dark" if self._mode == "light" else "light")
            if self.stack.currentWidget() is self.workspace:
                self._render_active_conversation()
        finally:
            self.setUpdatesEnabled(True)

    def _toggle_info_panel(self) -> None:
        self.info_panel.toggle_animated()

    # ------------------------------------------------------------------
    # Authentication & Navigation
    # ------------------------------------------------------------------

    def _on_authenticated(self, auth_payload: dict[str, Any], is_reconnect: bool = False) -> None:
        self._terminated_reason = None
        self._is_manual_disconnect = False
        self._reconnect_attempts = 0
        self._reconnect_timer.stop()

        self.rooms = list(auth_payload.get("rooms", ["General"]))
        self.users = list(auth_payload.get("users", []))
        if not is_reconnect:
            self.conversations.clear()
            self.unread_counts.clear()
            self.last_previews.clear()
            self.typing_map.clear()
            self._msg_conv_index.clear()

        history: dict[str, list[dict[str, Any]]] = auth_payload.get("history", {})
        for room in self.rooms:
            key: ConversationKey = ("room", room)
            msgs = list(history.get(room, []))
            bucket = self.conversations.setdefault(key, [])
            for m in msgs:
                if isinstance(m.get("ts"), int) and m["ts"] > self._latest_ts:
                    self._latest_ts = m["ts"]
                mid = str(m.get("msg_id", ""))
                if mid and mid in self._msg_conv_index:
                    continue
                bucket.append(m)
                if mid:
                    self._msg_conv_index[mid] = key
            if bucket:
                last = bucket[-1]
                self.last_previews[key] = (
                    self._format_preview(last),
                    format_local_msg_time(last),
                )

        dm_history: dict[str, list[dict[str, Any]]] = auth_payload.get("dm_history", {})
        for peer, msgs in dm_history.items():
            key = ("dm", peer)
            bucket = self.conversations.setdefault(key, [])
            for m in msgs:
                if isinstance(m.get("ts"), int) and m["ts"] > self._latest_ts:
                    self._latest_ts = m["ts"]
                mid = str(m.get("msg_id", ""))
                if mid and mid in self._msg_conv_index:
                    continue
                bucket.append(m)
                if mid:
                    self._msg_conv_index[mid] = key
            if bucket:
                last = bucket[-1]
                self.last_previews[key] = (
                    self._format_preview(last),
                    format_local_msg_time(last),
                )

        if not is_reconnect:
            default_room = (
                "General"
                if "General" in self.rooms
                else (self.rooms[0] if self.rooms else "General")
            )
            self.active_conv = ("room", default_room)

        self.sidebar.set_profile(
            self.client.nickname, self.client.role, self.client.avatar_color
        )
        self.chat_area.set_my_nickname(self.client.nickname)
        self.info_panel.configure_user(self.client.nickname, self.client.role)
        self.info_panel.update_join_qr(
            server_host=self.client.remote_addr[0] if self.client.remote_addr else None
        )
        if self.client.role == "admin":
            self.info_panel.update_bans(auth_payload.get("bans", []))

        self.stack.setCurrentWidget(self.workspace)
        fade_in(self.workspace, duration=MOTION["base_ms"])

        self._refresh_sidebar()
        self.info_panel.update_members(self.users)
        self._render_active_conversation()

        self.client.send_ping()
        self._stats_timer.start(1000)
        self._ping_timer.start(5000)

    def _return_to_login(self, error_msg: str = "") -> None:
        self._stats_timer.stop()
        self._ping_timer.stop()
        for t in self._typing_timers.values():
            t.stop()
        self._typing_timers.clear()
        self.chat_area.clear_composer()
        self.stack.setCurrentWidget(self.login_view)
        fade_in(self.login_view, duration=MOTION["base_ms"])
        self.login_view.set_error(error_msg)

    def _manual_disconnect(self) -> None:
        self._is_manual_disconnect = True
        self._reconnect_timer.stop()
        self._cancel_active_transfer()
        self.client.disconnect()
        self._return_to_login("")

    def _schedule_auto_reconnect(self) -> None:
        if self._reconnect_timer.isActive():
            return
        delay_ms = min(15000, 1000 * (2 ** self._reconnect_attempts))
        self._reconnect_attempts += 1
        self._show_toast(f"Connection lost. Reconnecting in {delay_ms // 1000}s…", is_error=True)
        self._reconnect_timer.start(delay_ms)

    def _attempt_auto_reconnect(self) -> None:
        if self._is_manual_disconnect or self._terminated_reason is not None:
            return
        host = self.login_view.host_entry.text().strip() or DEFAULT_HOST
        port = int(self.login_view.port_entry.text().strip() or DEFAULT_PORT)
        nick = self.login_view.nick_entry.text().strip() or self.client.nickname
        is_admin = self.login_view.admin_check.isChecked()
        pw = self.login_view.password_entry.text() if is_admin else ""
        prefs = LoginView._load_prefs()
        tokens = prefs.get("tokens", {}) if isinstance(prefs.get("tokens"), dict) else {}
        rtok = tokens.get(nick.lower()) if not is_admin else None
        since = self._latest_ts if self._latest_ts > 0 else None

        def worker() -> None:
            ok, res = self.client.connect(
                host=host,
                port=port,
                nickname=nick,
                avatar_color=self.client.avatar_color,
                is_admin=is_admin,
                password=pw,
                since=since,
                resume_token=rtok if isinstance(rtok, str) else None,
            )
            self._bridge.reconnect_finished.emit(ok, res)

        threading.Thread(target=worker, daemon=True).start()

    def _on_reconnect_finished(self, ok: bool, result: Any) -> None:
        if ok and isinstance(result, dict):
            self._on_authenticated(result, is_reconnect=True)
            self._show_toast("Reconnected!")
        elif not self._is_manual_disconnect and self._terminated_reason is None:
            if self._reconnect_attempts >= 6:
                self._return_to_login(str(result))
            else:
                self._schedule_auto_reconnect()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stats_timer.stop()
        self._ping_timer.stop()
        self._cancel_active_transfer()
        self.client.disconnect(silent=True)
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # Periodic Stats & Ping
    # ------------------------------------------------------------------

    def _refresh_stats_tick(self) -> None:
        stats = self.client.get_stats()
        self.info_panel.update_network_stats(stats)
        self.chat_area.set_rtt(stats.get("last_rtt_ms"))

    def _ping_tick(self) -> None:
        if self.client.connected:
            self.client.send_ping()

    # ------------------------------------------------------------------
    # Conversation Actions
    # ------------------------------------------------------------------

    def _select_conversation(self, conv_type: str, target: str) -> None:
        if conv_type == "dm":
            match = next(
                (
                    u["nickname"]
                    for u in self.users
                    if u["nickname"].lower() == target.lower()
                ),
                target,
            )
            key: ConversationKey = ("dm", match)
        else:
            key = ("room", target)

        old_key = self.active_conv
        self.chat_area.clear_composer()
        self.active_conv = key
        self.unread_counts[key] = 0
        if not self.sidebar.update_row(
            old_key,
            self.last_previews.get(old_key),
            self.unread_counts.get(old_key, 0),
            is_active=False,
        ) or not self.sidebar.update_row(
            key, self.last_previews.get(key), 0, is_active=True
        ):
            self._refresh_sidebar()
        self._render_active_conversation()

    def _send_text(self, text: str) -> None:
        conv_type, target = self.active_conv
        if conv_type == "room":
            ok = self.client.send_room_message(target, text)
        else:
            ok = self.client.send_dm(target, text)
        if not ok:
            failed_msg = {
                "msg_id": f"failed_{utc_now_ms()}",
                "sender": self.client.nickname,
                "from": self.client.nickname,
                "to": target if conv_type == "dm" else None,
                "room": target if conv_type == "room" else None,
                "avatar_color": self.client.avatar_color,
                "text": text,
                "ts": utc_now_ms(),
                "timestamp": local_time_str(),
                "_failed": True,
                "_conv": (conv_type, target),
            }
            self.conversations.setdefault((conv_type, target), []).append(failed_msg)
            if self._is_active((conv_type, target)):
                self.chat_area.append_message(failed_msg)

    def _retry_failed_message(self, msg_data: dict[str, Any]) -> None:
        conv = msg_data.get("_conv") or self.active_conv
        conv_type, target = conv
        text = str(msg_data.get("text", ""))
        if not text:
            return
        ok = (
            self.client.send_room_message(target, text)
            if conv_type == "room"
            else self.client.send_dm(target, text)
        )
        if not ok:
            self._show_toast("Still offline — could not resend.", is_error=True)
            return
        msgs = self.conversations.get(conv, [])
        self.conversations[conv] = [m for m in msgs if m.get("msg_id") != msg_data.get("msg_id")]
        if self._is_active(conv):
            self._render_active_conversation()

    def _cancel_active_transfer(self) -> None:
        if self._transfer_cancel is not None:
            self._transfer_cancel.set()

    def _on_transfer_progress(self, label: str, pct: int) -> None:
        self.chat_area.show_transfer_progress(label, pct)

    def _on_transfer_finished(self, ok: bool, message: str) -> None:
        self._transfer_active = False
        self._transfer_cancel = None
        self.chat_area.hide_transfer_progress()
        if message:
            self._show_toast(message, is_error=not ok)

    def _send_file(self, file_path: str, caption: str) -> None:
        if self._transfer_active:
            self._show_toast("Another file transfer is in progress.", is_error=True)
            return
        path = Path(file_path)
        if not path.is_file():
            self._show_toast("File does not exist.", is_error=True)
            return
        size = path.stat().st_size
        if size <= 0:
            self._show_toast("Cannot send an empty file.", is_error=True)
            return
        if size > MAX_FILE_SIZE:
            self._show_toast(
                f"File exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB limit.",
                is_error=True,
            )
            return

        conv_type, target = self.active_conv
        cancel_ev = threading.Event()
        self._transfer_active = True
        self._transfer_cancel = cancel_ev
        self.chat_area.show_transfer_progress(f"Uploading {path.name}…", 0)
        last_emit = [0.0]

        def _on_progress(sent: int, total: int, speed_bps: float) -> None:
            now = time.monotonic()
            if sent < total and (now - last_emit[0]) < 0.05:
                return
            last_emit[0] = now
            pct = int((sent / total) * 100) if total > 0 else 0
            label = f"Uploading {path.name} · {format_bytes(int(speed_bps))}/s"
            self._bridge.transfer_progress.emit(label, pct)

        def _worker() -> None:
            ok, err = self.client.send_file_chunked(
                conv_type,
                target,
                path,
                caption=caption,
                on_progress=_on_progress,
                cancel_event=cancel_ev,
            )
            msg = "" if ok else (err or "Upload failed.")
            self._bridge.transfer_finished.emit(ok, msg)

        threading.Thread(target=_worker, name="DesktopFileUpload", daemon=True).start()

    def _send_typing(self, is_typing: bool) -> None:
        conv_type, target = self.active_conv
        self.client.send_typing(conv_type, target, is_typing)

    def _request_file_download(self, file_id: str, filename: str) -> None:
        if not file_id:
            self._show_toast("Attachment data is unavailable.", is_error=True)
            return
        if self._transfer_active:
            self._show_toast("Another file transfer is in progress.", is_error=True)
            return
        save_path, _ = QFileDialog.getSaveFileName(self, "Save Attachment", filename)
        if not save_path:
            return
        cancel_ev = threading.Event()
        self._transfer_active = True
        self._transfer_cancel = cancel_ev
        self.chat_area.show_transfer_progress(f"Downloading {filename}…", 0)
        last_emit = [0.0]

        def _on_progress(recvd: int, total: int, speed_bps: float) -> None:
            now = time.monotonic()
            if recvd < total and (now - last_emit[0]) < 0.05:
                return
            last_emit[0] = now
            pct = int((recvd / total) * 100) if total > 0 else 0
            label = f"Downloading {filename} · {format_bytes(int(speed_bps))}/s"
            self._bridge.transfer_progress.emit(label, pct)

        def _worker() -> None:
            ok, err = self.client.download_file(
                file_id,
                save_path,
                on_progress=_on_progress,
                cancel_event=cancel_ev,
            )
            msg = f"Saved {filename}" if ok else (err or "Download failed.")
            self._bridge.transfer_finished.emit(ok, msg)

        threading.Thread(target=_worker, name="DesktopFileDownload", daemon=True).start()

    # ------------------------------------------------------------------
    # Non-Blocking Animated Toast
    # ------------------------------------------------------------------

    def _show_toast(self, message: str, is_error: bool = False) -> None:
        self._dismiss_toast()
        p = PALETTES[self._mode]
        toast = QFrame(self)
        bg = p["danger"] if is_error else p["bg_surface"]
        fg = p["danger_text"] if is_error else p["text_primary"]
        toast.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border: 1px solid {p['border']}; border-radius: {RADII['md']}px; }}"
        )
        row = QHBoxLayout(toast)
        row.setContentsMargins(14, 8, 10, 8)
        row.setSpacing(10)

        lbl = QLabel(message)
        lbl.setFont(make_font(9, bold=True))
        lbl.setStyleSheet(f"color: {fg}; background: transparent;")
        row.addWidget(lbl)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(22, 22)
        close_btn.setStyleSheet(
            f"color: {fg}; background: transparent; border: none; font-weight: 700;"
        )
        close_btn.clicked.connect(self._dismiss_toast)
        row.addWidget(close_btn)

        toast.adjustSize()
        toast.move(max(12, (self.width() - toast.width()) // 2), 16)
        toast.show()
        toast.raise_()
        fade_in(toast, duration=MOTION["fast_ms"])

        self._toast_frame = toast
        self._toast_timer.start(4000)

    def _dismiss_toast(self) -> None:
        self._toast_timer.stop()
        if self._toast_frame is not None:
            self._toast_frame.deleteLater()
            self._toast_frame = None

    # ------------------------------------------------------------------
    # Server Event Dispatcher (Main Qt Thread)
    # ------------------------------------------------------------------

    def _handle_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == MsgType.ROOM_MSG:
            self._ingest_message(("room", str(payload.get("room", "General"))), payload)

        elif event_type == MsgType.DM_MSG:
            sender = str(payload.get("from", ""))
            recipient = str(payload.get("to", ""))
            peer = recipient if sender.lower() == self.client.nickname.lower() else sender
            self._ingest_message(("dm", peer), payload)

        elif event_type == MsgType.FILE_MSG:
            ttype = str(payload.get("target_type", "room"))
            target = str(payload.get("target", "General"))
            if ttype == "dm":
                sender = str(payload.get("sender", ""))
                peer = target if sender.lower() == self.client.nickname.lower() else sender
                key: ConversationKey = ("dm", peer)
            else:
                key = ("room", target)
            self._ingest_message(key, payload)

        elif event_type == MsgType.SYSTEM_MSG:
            room = payload.get("room")
            sys_item = {
                "kind": "system",
                "text": payload.get("text", ""),
                "timestamp": payload.get("timestamp", ""),
                "level": payload.get("level", "info"),
            }
            if room and room in self.rooms:
                k = ("room", room)
                self.conversations.setdefault(k, []).append(sys_item)
                if self._is_active(k):
                    self.chat_area.append_message(sys_item)
            else:
                gk: ConversationKey = ("room", "General")
                self.conversations.setdefault(gk, []).append(sys_item)
                if self._is_active(gk):
                    self.chat_area.append_message(sys_item)

        elif event_type == MsgType.PRESENCE:
            self.users = list(payload.get("users", []))
            self.rooms = list(payload.get("rooms", self.rooms))
            online_set = {u["nickname"].lower() for u in self.users}
            for (k, nick_key), timer in list(self._typing_timers.items()):
                if nick_key not in online_set:
                    timer.stop()
                    self._typing_timers.pop((k, nick_key), None)
                    tset = self.typing_map.get(k)
                    if tset:
                        for n in list(tset):
                            if n.lower() == nick_key:
                                tset.discard(n)
                        if self._is_active(k):
                            self.chat_area.set_typing_users(sorted(tset))
            self._refresh_sidebar()
            self.info_panel.update_members(self.users)
            self._update_active_header()

        elif event_type == MsgType.TYPING:
            nick = str(payload.get("nickname", ""))
            ttype = str(payload.get("target_type", "room"))
            target = str(payload.get("target", ""))
            is_typing = bool(payload.get("is_typing", False))
            k = ("dm", nick) if ttype == "dm" else ("room", target)
            tset = self.typing_map.setdefault(k, set())
            tkey = (k, nick.lower())
            old_timer = self._typing_timers.pop(tkey, None)
            if old_timer is not None:
                old_timer.stop()
            if is_typing:
                tset.add(nick)
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(lambda ck=k, cn=nick: self._expire_typing(ck, cn))
                timer.start(4000)
                self._typing_timers[tkey] = timer
            else:
                tset.discard(nick)
            if self._is_active(k):
                self.chat_area.set_typing_users(sorted(tset))

        elif event_type == MsgType.REACT_UPDATE:
            msg_id = str(payload.get("msg_id", ""))
            reactions = payload.get("reactions", {})
            k = self._msg_conv_index.get(msg_id)
            if k and k in self.conversations:
                for msg in self.conversations[k]:
                    if msg.get("msg_id") == msg_id:
                        msg["reactions"] = reactions
                        break
                if self._is_active(k):
                    self.chat_area.update_message_reactions(msg_id, reactions)

        elif event_type == MsgType.PONG:
            self.chat_area.set_rtt(payload.get("rtt_ms"))

        elif event_type == MsgType.BAN_LIST:
            self.info_panel.update_bans(payload.get("bans", []))

        elif event_type == MsgType.KICKED:
            reason = str(payload.get("reason", "Kicked by administrator"))
            self._terminated_reason = f"Kicked: {reason}"
            self._return_to_login(self._terminated_reason)
            QMessageBox.warning(self, "Kicked", f"You were kicked.\n\nReason: {reason}")

        elif event_type == MsgType.BANNED:
            reason = str(payload.get("reason", "Banned by administrator"))
            self._terminated_reason = f"Banned: {reason}"
            self._return_to_login(self._terminated_reason)
            QMessageBox.critical(self, "Banned", f"You were banned.\n\nReason: {reason}")

        elif event_type == MsgType.ERROR:
            self._show_toast(str(payload.get("message", "Unknown error")), is_error=True)

        elif event_type == "DISCONNECTED":
            if self._terminated_reason is None and not self._is_manual_disconnect:
                if self.stack.currentWidget() is self.workspace:
                    self._schedule_auto_reconnect()
                else:
                    self._return_to_login(
                        str(payload.get("reason", "Disconnected from server."))
                    )

    def _ingest_message(self, key: ConversationKey, payload: dict[str, Any]) -> None:
        if key[0] == "dm":
            existing = next(
                (
                    k
                    for k in self.conversations
                    if k[0] == "dm" and k[1].lower() == key[1].lower()
                ),
                None,
            )
            if existing is not None:
                key = existing

        self.conversations.setdefault(key, []).append(payload)
        if isinstance(payload.get("ts"), int) and payload["ts"] > self._latest_ts:
            self._latest_ts = payload["ts"]
        msg_id = str(payload.get("msg_id", ""))
        if msg_id:
            self._msg_conv_index[msg_id] = key

        self.last_previews[key] = (
            self._format_preview(payload),
            format_local_msg_time(payload),
        )

        sender = str(payload.get("sender") or payload.get("from", ""))
        if sender:
            self._expire_typing(key, sender)

        if self._is_active(key):
            self.chat_area.append_message(payload)
        else:
            self.unread_counts[key] = self.unread_counts.get(key, 0) + 1

        if not self.sidebar.update_row(
            key, self.last_previews[key], self.unread_counts.get(key, 0)
        ):
            self._refresh_sidebar()

    def _expire_typing(self, key: ConversationKey, nick: str) -> None:
        t = self._typing_timers.pop((key, nick.lower()), None)
        if t is not None:
            t.stop()
        tset = self.typing_map.get(key)
        if not tset:
            return
        tset.discard(nick)
        if self._is_active(key):
            self.chat_area.set_typing_users(sorted(tset))

    def _is_active(self, key: ConversationKey) -> bool:
        return (
            self.active_conv[0] == key[0]
            and self.active_conv[1].lower() == key[1].lower()
        )

    @staticmethod
    def _format_preview(msg: dict[str, Any]) -> str:
        sender = msg.get("sender") or msg.get("from", "")
        if "filename" in msg:
            return f"{sender}: {msg['filename']}"
        return f"{sender}: {msg.get('text', '')}"

    def _refresh_sidebar(self) -> None:
        self.sidebar.update_data(
            rooms=self.rooms,
            users=self.users,
            active_conv=self.active_conv,
            unread_counts=self.unread_counts,
            last_previews=self.last_previews,
        )

    def _update_active_header(self) -> None:
        conv_type, target = self.active_conv
        if conv_type == "room":
            idx = self.rooms.index(target) if target in self.rooms else 0
            color = AVATAR_COLORS[idx % len(AVATAR_COLORS)]
            self.chat_area.set_header(
                title=f"# {target}",
                subtitle=f"{len(self.users)} online  •  TCP Broadcast Room",
                avatar_text="#",
                avatar_color=color,
                online_dot=False,
            )
        else:
            peer = next(
                (u for u in self.users if u["nickname"].lower() == target.lower()), None
            )
            color = peer.get("avatar_color", "#0084FF") if peer else "#65676B"
            status = (
                "Active now  •  Direct Message"
                if peer
                else "Offline  •  Direct Message"
            )
            self.chat_area.set_header(
                title=target,
                subtitle=status,
                avatar_text=initials_for(target),
                avatar_color=color,
                online_dot=peer is not None,
            )

    def _render_active_conversation(self) -> None:
        self._update_active_header()
        msgs = self.conversations.get(self.active_conv, [])
        self.chat_area.render_messages(msgs)
        self.chat_area.set_typing_users(
            sorted(self.typing_map.get(self.active_conv, set()))
        )

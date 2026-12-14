"""Cosmos-styled PySide6 center conversation pane with fluid animations and smart scroll."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from client.ui.animations import fade_in
from client.ui.icons import svg_icon
from client.ui.message_bubble import MessageBubble, SystemPill
from client.ui.theme import PALETTES, create_avatar_pixmap, make_font
from shared.design_tokens import AVATAR_SIZES, ICON_SIZES, MOTION, RADII

EMOJIS = [
    "😀", "😂", "😍", "🥳", "😎",
    "🤔", "😭", "👍", "👏", "🔥",
    "❤️", "✨", "🎉", "💯", "🙏",
    "👀", "💻", "🌐", "📡", "🚀",
]


class _ComposerTextEdit(QPlainTextEdit):
    """Multi-line composer: Enter sends, Shift+Enter inserts newline, auto-grows up to ~5 lines."""

    returnPressed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setPlaceholderText("Type a message")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(40)
        self.textChanged.connect(self._adjust_height)

    def text(self) -> str:
        return self.toPlainText()

    def insert(self, s: str) -> None:
        self.insertPlainText(s)

    def _adjust_height(self) -> None:
        doc = self.document()
        doc.setTextWidth(max(120, self.viewport().width()))
        doc_h = int(doc.size().height()) + 18
        self.setFixedHeight(max(40, min(116, doc_h)))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
            else:
                event.accept()
                self.returnPressed.emit()
            return
        super().keyPressEvent(event)


class ChatArea(QWidget):
    """Center conversation panel with header, scrollable message feed, and pill composer."""

    send_text_requested = Signal(str)
    send_file_requested = Signal(str, str)
    typing_changed = Signal(bool)
    react_requested = Signal(str, str)
    ping_requested = Signal()
    toggle_sidebar_requested = Signal()
    toggle_info_requested = Signal()
    file_download_requested = Signal(str, str)
    cancel_transfer_requested = Signal()
    retry_requested = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        self._mode = "light"
        self._my_nickname = ""
        self._bubbles_by_id: dict[str, MessageBubble] = {}
        self._typing_active = False
        self._unread_below = 0
        self._empty_lbl: QLabel | None = None
        self._last_msg: dict[str, Any] | None = None
        self._last_date_key: str | None = None
        self._render_gen = 0

        self._typing_timer = QTimer(self)
        self._typing_timer.setSingleShot(True)
        self._typing_timer.timeout.connect(self._stop_typing)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Header
        header = QFrame()
        header.setObjectName("ChatHeader")
        header.setFixedHeight(64)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(16, 10, 16, 10)
        h_layout.setSpacing(10)

        self.sidebar_btn = QPushButton()
        self.sidebar_btn.setObjectName("IconBtn")
        self.sidebar_btn.setFixedSize(34, 34)
        self.sidebar_btn.setToolTip("Toggle Chats drawer")
        self.sidebar_btn.clicked.connect(self.toggle_sidebar_requested.emit)
        h_layout.addWidget(self.sidebar_btn)

        self.conv_avatar = QLabel()
        self.conv_avatar.setFixedSize(AVATAR_SIZES["md"], AVATAR_SIZES["md"])
        h_layout.addWidget(self.conv_avatar)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.conv_title = QLabel("# General")
        self.conv_title.setFont(make_font(12, bold=True))
        self.conv_subtitle = QLabel("TCP Broadcast Room")
        self.conv_subtitle.setObjectName("MutedLabel")
        self.conv_subtitle.setFont(make_font(9))
        title_col.addWidget(self.conv_title)
        title_col.addWidget(self.conv_subtitle)
        h_layout.addLayout(title_col, 1)

        self.rtt_btn = QPushButton("● -- ms")
        self.rtt_btn.setObjectName("RttPill")
        self.rtt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rtt_btn.clicked.connect(self.ping_requested.emit)
        h_layout.addWidget(self.rtt_btn)

        self.info_btn = QPushButton()
        self.info_btn.setObjectName("IconBtn")
        self.info_btn.setFixedSize(34, 34)
        self.info_btn.setToolTip("Toggle Info & Network Inspector")
        self.info_btn.clicked.connect(self.toggle_info_requested.emit)
        h_layout.addWidget(self.info_btn)

        root.addWidget(header)

        # 2. Message feed
        feed_host = QWidget()
        feed_host_layout = QVBoxLayout(feed_host)
        feed_host_layout.setContentsMargins(0, 0, 0, 0)
        feed_host_layout.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("FeedScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

        self.feed_content = QWidget()
        self.feed_content.setObjectName("ChatFeedContent")
        self.feed_layout = QVBoxLayout(self.feed_content)
        self.feed_layout.setContentsMargins(6, 12, 6, 12)
        self.feed_layout.setSpacing(2)
        self.feed_layout.addStretch(1)
        self.scroll.setWidget(self.feed_content)

        feed_host_layout.addWidget(self.scroll, 1)

        # Floating "New messages" pill
        self.jump_btn = QPushButton("New messages", feed_host)
        self.jump_btn.setObjectName("JumpPill")
        self.jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump_btn.setVisible(False)
        self.jump_btn.clicked.connect(self._jump_to_latest)

        root.addWidget(feed_host, 1)

        # 3. Typing bar
        self.typing_label = QLabel("")
        self.typing_label.setObjectName("MutedLabel")
        self.typing_label.setFont(make_font(9, italic=True))
        self.typing_label.setContentsMargins(18, 2, 18, 2)
        root.addWidget(self.typing_label)

        # 3.5. File transfer progress bar (hidden until active)
        self.transfer_bar = QFrame()
        self.transfer_bar.setObjectName("TransferBar")
        self.transfer_bar.setVisible(False)
        tb_layout = QHBoxLayout(self.transfer_bar)
        tb_layout.setContentsMargins(16, 6, 16, 6)
        tb_layout.setSpacing(10)

        self.transfer_label = QLabel("Transferring…")
        self.transfer_label.setFont(make_font(8, bold=True))
        tb_layout.addWidget(self.transfer_label)

        self.transfer_progress = QProgressBar()
        self.transfer_progress.setRange(0, 100)
        self.transfer_progress.setValue(0)
        self.transfer_progress.setTextVisible(True)
        self.transfer_progress.setFixedHeight(16)
        tb_layout.addWidget(self.transfer_progress, 1)

        self.transfer_cancel_btn = QPushButton("Cancel")
        self.transfer_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.transfer_cancel_btn.clicked.connect(self.cancel_transfer_requested.emit)
        tb_layout.addWidget(self.transfer_cancel_btn)
        root.addWidget(self.transfer_bar)

        # 4. Composer bar
        composer = QFrame()
        composer.setObjectName("ComposerBar")
        c_layout = QHBoxLayout(composer)
        c_layout.setContentsMargins(12, 10, 12, 10)
        c_layout.setSpacing(8)

        self.attach_btn = QPushButton()
        self.attach_btn.setObjectName("IconBtn")
        self.attach_btn.setFixedSize(36, 36)
        self.attach_btn.setToolTip("Attach file (max 200 MB)")
        self.attach_btn.clicked.connect(self._choose_file)
        c_layout.addWidget(self.attach_btn)

        self.emoji_btn = QPushButton()
        self.emoji_btn.setObjectName("IconBtn")
        self.emoji_btn.setFixedSize(36, 36)
        self.emoji_btn.setToolTip("Insert emoji")
        self.emoji_btn.clicked.connect(self._toggle_emoji_picker)
        c_layout.addWidget(self.emoji_btn)

        self.msg_entry = _ComposerTextEdit()
        self.msg_entry.textChanged.connect(lambda: self._on_entry_changed(self.msg_entry.text()))
        self.msg_entry.returnPressed.connect(self._submit_text)
        c_layout.addWidget(self.msg_entry, 1)

        self.send_btn = QPushButton()
        self.send_btn.setObjectName("IconBtn")
        self.send_btn.setFixedSize(40, 40)
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.clicked.connect(self._on_send_btn)
        c_layout.addWidget(self.send_btn)

        root.addWidget(composer)

        # Emoji popup
        self._emoji_popup = QFrame(self)
        self._emoji_popup.setVisible(False)
        grid = QGridLayout(self._emoji_popup)
        grid.setContentsMargins(8, 8, 8, 8)
        grid.setSpacing(4)
        for idx, em in enumerate(EMOJIS):
            r, c = divmod(idx, 5)
            btn = QPushButton(em)
            btn.setFixedSize(32, 32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, e=em: self._insert_emoji(e))
            grid.addWidget(btn, r, c)

        self.set_theme_mode("light")

    def set_theme_mode(self, mode: str) -> None:
        self._mode = mode
        p = PALETTES[mode]
        fg = p["text_primary"]
        self.sidebar_btn.setIcon(svg_icon("panel_left", fg, ICON_SIZES["md"]))
        self.info_btn.setIcon(svg_icon("info", fg, ICON_SIZES["md"]))
        self.attach_btn.setIcon(svg_icon("paperclip", fg, ICON_SIZES["md"]))
        self.emoji_btn.setIcon(svg_icon("smile", fg, ICON_SIZES["md"]))
        self.jump_btn.setIcon(svg_icon("arrow_down", p["btn_primary_text"], 14))
        self.transfer_bar.setStyleSheet(
            f"QFrame#TransferBar {{ background-color: {p['bg_surface']}; border-top: 1px solid {p['border']}; }}"
        )
        self.transfer_label.setStyleSheet(f"color: {p['text_primary']}; background: transparent;")
        self.transfer_progress.setStyleSheet(
            f"QProgressBar {{ background-color: {p['bg_input']}; color: {p['text_primary']}; "
            f"border: 1px solid {p['border']}; border-radius: 6px; text-align: center; font-size: 10px; }}"
            f"QProgressBar::chunk {{ background-color: {p['btn_primary']}; border-radius: 5px; }}"
        )
        self.transfer_cancel_btn.setStyleSheet(
            f"QPushButton {{ background-color: {p['bg_input']}; color: {p['text_primary']}; "
            f"border: 1px solid {p['border']}; border-radius: {RADII['sm']}px; padding: 3px 10px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {p['bg_hover']}; }}"
        )
        self._emoji_popup.setStyleSheet(
            f"QFrame {{ background-color: {p['bg_surface']}; border: 1px solid {p['border']}; border-radius: {RADII['md']}px; }}"
            f"QPushButton {{ background: transparent; border-radius: {RADII['sm']}px; font-size: 16px; }}"
            f"QPushButton:hover {{ background-color: {p['bg_hover']}; }}"
        )
        self.msg_entry.setStyleSheet(
            f"QPlainTextEdit {{ background-color: {p['bg_input']}; color: {p['text_primary']}; "
            f"border: 1px solid {p['border']}; border-radius: {RADII['lg']}px; padding: 8px 14px; }}"
            f"QPlainTextEdit:focus {{ border: 1px solid {p['accent']}; }}"
        )
        self._sync_send_btn()

    def set_my_nickname(self, nickname: str) -> None:
        self._my_nickname = nickname

    def set_header(
        self,
        title: str,
        subtitle: str,
        avatar_text: str,
        avatar_color: str,
        online_dot: bool = False,
    ) -> None:
        ring = PALETTES[self._mode]["bg_surface"]
        self.conv_avatar.setPixmap(
            create_avatar_pixmap(
                avatar_text, avatar_color, size=AVATAR_SIZES["md"], online_dot=online_dot, ring_hex=ring
            )
        )
        self.conv_title.setText(title)
        self.conv_subtitle.setText(subtitle)

    def set_rtt(self, rtt_ms: float | None) -> None:
        p = PALETTES[self._mode]
        if isinstance(rtt_ms, (int, float)) and 0.0 <= float(rtt_ms) <= 60000.0:
            val = float(rtt_ms)
            self.rtt_btn.setText(f"● {val:.1f} ms")
            if val < 100.0:
                color = p["rtt_good"]
            elif val < 300.0:
                color = p["rtt_warn"]
            else:
                color = p["rtt_bad"]
        else:
            self.rtt_btn.setText("● -- ms")
            color = p["text_secondary"]
        self.rtt_btn.setStyleSheet(f"color: {color};")

    def set_typing_users(self, users: list[str]) -> None:
        if not users:
            self.typing_label.setText("")
        elif len(users) == 1:
            self.typing_label.setText(f"{users[0]} is typing…")
        else:
            self.typing_label.setText(f"{', '.join(users[:2])} are typing…")

    def render_messages(self, messages: list[dict[str, Any]]) -> None:
        self._render_gen += 1
        self._older_messages = list(messages[:-120]) if len(messages) > 120 else []
        visible = messages[-120:] if len(messages) > 120 else messages

        self.feed_content.setUpdatesEnabled(False)
        try:
            while self.feed_layout.count() > 1:
                item = self.feed_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.deleteLater()
            self._bubbles_by_id.clear()
            self._empty_lbl = None
            self._last_msg = None
            self._last_date_key = None
            self._load_older_btn: QPushButton | None = None
            self._hide_jump_pill()

            if not messages:
                self._show_empty_state()
                return

            if self._older_messages:
                btn = QPushButton(f"Load earlier messages ({len(self._older_messages)})")
                btn.setObjectName("SecondaryPill")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(self._load_more_older)
                self.feed_layout.insertWidget(0, btn, 0, Qt.AlignmentFlag.AlignHCenter)
                self._load_older_btn = btn

            for msg in visible:
                self._append_widget(msg, animate=False, scroll=False)
            self._scroll_to_bottom()
        finally:
            self.feed_content.setUpdatesEnabled(True)

    def _load_more_older(self) -> None:
        if not getattr(self, "_older_messages", None):
            return
        chunk = self._older_messages[-80:]
        self._older_messages = self._older_messages[:-80]
        sb = self.scroll.verticalScrollBar()
        old_max = sb.maximum()
        old_val = sb.value()

        self.feed_content.setUpdatesEnabled(False)
        try:
            if self._load_older_btn is not None:
                if self._older_messages:
                    self._load_older_btn.setText(
                        f"Load earlier messages ({len(self._older_messages)})"
                    )
                    insert_at = 1
                else:
                    self._load_older_btn.deleteLater()
                    self._load_older_btn = None
                    insert_at = 0
            else:
                insert_at = 0

            prev_msg = None
            for offset, msg in enumerate(chunk):
                sender = str(msg.get("sender") or msg.get("from", ""))
                is_me = sender.lower() == self._my_nickname.lower()
                prev_sender = (
                    str(prev_msg.get("sender") or prev_msg.get("from", ""))
                    if prev_msg and prev_msg.get("kind") != "system"
                    else ""
                )
                grouped = (
                    prev_sender.lower() == sender.lower()
                    and abs(float(msg.get("ts") or 0) - float(prev_msg.get("ts") or 0)) < 3 * 60 * 1000
                )
                bubble = MessageBubble(msg_data=msg, is_me=is_me, mode=self._mode, grouped=grouped)
                bubble.react_clicked.connect(self.react_requested.emit)
                bubble.file_download_requested.connect(self.file_download_requested.emit)
                bubble.retry_requested.connect(self.retry_requested.emit)
                self.feed_layout.insertWidget(insert_at + offset, bubble)
                msg_id = str(msg.get("msg_id", ""))
                if msg_id:
                    self._bubbles_by_id[msg_id] = bubble
                prev_msg = msg
        finally:
            self.feed_content.setUpdatesEnabled(True)

        QTimer.singleShot(0, lambda: sb.setValue(old_val + (sb.maximum() - old_max)))

    def append_message(self, msg: dict[str, Any]) -> None:
        if self._empty_lbl is not None:
            self._empty_lbl.deleteLater()
            self._empty_lbl = None
        near = self._is_near_bottom()
        self._append_widget(msg, animate=True, scroll=near)
        if not near:
            self._unread_below += 1
            self._show_jump_pill()

    def update_message_reactions(self, msg_id: str, reactions: dict[str, list[str]]) -> None:
        bubble = self._bubbles_by_id.get(msg_id)
        if bubble is not None:
            bubble.update_reactions(reactions)

    def _show_empty_state(self) -> None:
        lbl = QLabel("No messages yet — say hi")
        lbl.setObjectName("MutedLabel")
        lbl.setFont(make_font(11))
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setContentsMargins(0, 60, 0, 20)
        self.feed_layout.insertWidget(0, lbl)
        self._empty_lbl = lbl

    @staticmethod
    def _format_date_label(ts_val: Any) -> tuple[str | None, str]:
        if not isinstance(ts_val, (int, float)) or ts_val <= 0:
            return None, ""
        d = datetime.fromtimestamp(ts_val / 1000.0).date()
        today = date.today()
        if d == today:
            return d.isoformat(), "Today"
        if d == today - timedelta(days=1):
            return d.isoformat(), "Yesterday"
        fmt = "%b %d" if d.year == today.year else "%b %d, %Y"
        return d.isoformat(), d.strftime(fmt)

    def _maybe_insert_date_separator(self, msg: dict[str, Any]) -> None:
        key, label = self._format_date_label(msg.get("ts"))
        if not key or key == self._last_date_key:
            return
        self._last_date_key = key
        p = PALETTES[self._mode]
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 10, 0, 6)
        rl.addStretch(1)
        pill = QLabel(label)
        pill.setFont(make_font(8, bold=True))
        pill.setStyleSheet(
            f"background-color: {p['bg_card']}; color: {p['text_secondary']}; "
            f"border-radius: {RADII['md']}px; padding: 3px 10px;"
        )
        rl.addWidget(pill)
        rl.addStretch(1)
        self.feed_layout.insertWidget(self.feed_layout.count() - 1, row)

    def _append_widget(
        self, msg: dict[str, Any], animate: bool = True, scroll: bool = True
    ) -> None:
        self._maybe_insert_date_separator(msg)
        idx = self.feed_layout.count() - 1
        if msg.get("kind") == "system":
            w: QWidget = SystemPill(
                text=str(msg.get("text", "")),
                timestamp=str(msg.get("timestamp", "")),
                level=str(msg.get("level", "info")),
                mode=self._mode,
            )
            self.feed_layout.insertWidget(idx, w)
        else:
            sender = str(msg.get("sender") or msg.get("from", ""))
            is_me = sender.lower() == self._my_nickname.lower()
            prev = self._last_msg
            prev_sender = (
                str(prev.get("sender") or prev.get("from", ""))
                if prev and prev.get("kind") != "system"
                else ""
            )
            grouped = (
                prev_sender.lower() == sender.lower()
                and abs(float(msg.get("ts") or 0) - float(prev.get("ts") or 0)) < 3 * 60 * 1000
            )
            bubble = MessageBubble(msg_data=msg, is_me=is_me, mode=self._mode, grouped=grouped)
            bubble.react_clicked.connect(self.react_requested.emit)
            bubble.file_download_requested.connect(self.file_download_requested.emit)
            bubble.retry_requested.connect(self.retry_requested.emit)
            self.feed_layout.insertWidget(idx, bubble)
            msg_id = str(msg.get("msg_id", ""))
            if msg_id:
                self._bubbles_by_id[msg_id] = bubble
            w = bubble
        self._last_msg = msg

        if animate:
            fade_in(w, duration=MOTION["fast_ms"])
        if scroll:
            self._scroll_to_bottom()

    def _is_near_bottom(self) -> bool:
        sb = self.scroll.verticalScrollBar()
        return sb.maximum() - sb.value() <= 120

    def _scroll_to_bottom(self) -> None:
        QTimer.singleShot(
            20,
            lambda: self.scroll.verticalScrollBar().setValue(
                self.scroll.verticalScrollBar().maximum()
            ),
        )

    def _on_scroll_changed(self, _val: int) -> None:
        if self._is_near_bottom():
            self._hide_jump_pill()

    def _show_jump_pill(self) -> None:
        self.jump_btn.setText(
            f"{self._unread_below} new message{'s' if self._unread_below > 1 else ''}"
        )
        self.jump_btn.adjustSize()
        self._position_jump_btn()
        self.jump_btn.setVisible(True)
        self.jump_btn.raise_()

    def _hide_jump_pill(self) -> None:
        self._unread_below = 0
        self.jump_btn.setVisible(False)

    def _jump_to_latest(self) -> None:
        self._hide_jump_pill()
        self._scroll_to_bottom()

    def _position_jump_btn(self) -> None:
        parent = self.jump_btn.parentWidget()
        if parent is not None:
            x = max(8, (parent.width() - self.jump_btn.width()) // 2)
            y = max(8, parent.height() - self.jump_btn.height() - 14)
            self.jump_btn.move(x, y)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_jump_btn()

    def _sync_send_btn(self) -> None:
        p = PALETTES[self._mode]
        has_text = bool(self.msg_entry.text().strip())
        if has_text:
            self.send_btn.setIcon(svg_icon("send", p["btn_primary_text"], ICON_SIZES["md"]))
            self.send_btn.setStyleSheet(
                f"QPushButton {{ background-color: {p['btn_primary']}; border-radius: {RADII['lg']}px; border: none; }}"
                f"QPushButton:hover {{ background-color: {p['btn_primary_hover']}; }}"
            )
        else:
            self.send_btn.setIcon(svg_icon("thumbs_up", p["text_primary"], ICON_SIZES["md"]))
            self.send_btn.setStyleSheet(
                f"QPushButton {{ background-color: {p['bg_input']}; border: 1px solid {p['border']}; border-radius: {RADII['lg']}px; }}"
                f"QPushButton:hover {{ background-color: {p['bg_hover']}; }}"
            )

    def _on_entry_changed(self, text: str) -> None:
        self._sync_send_btn()
        if text.strip():
            if not self._typing_active:
                self._typing_active = True
                self.typing_changed.emit(True)
            self._typing_timer.start(2500)
        else:
            self._stop_typing()

    def _stop_typing(self) -> None:
        self._typing_timer.stop()
        if self._typing_active:
            self._typing_active = False
            self.typing_changed.emit(False)

    def _on_send_btn(self) -> None:
        if self.msg_entry.text().strip():
            self._submit_text()
        else:
            self.send_text_requested.emit("👍")

    def _submit_text(self) -> None:
        text = self.msg_entry.text().strip()
        if not text:
            return
        self.msg_entry.clear()
        self._stop_typing()
        self.send_text_requested.emit(text)

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Send File over TCP")
        if not path:
            return
        caption = self.msg_entry.text().strip()
        if caption:
            self.msg_entry.clear()
        self.send_file_requested.emit(path, caption)

    def _toggle_emoji_picker(self) -> None:
        if self._emoji_popup.isVisible():
            self._emoji_popup.setVisible(False)
            return
        self._emoji_popup.adjustSize()
        x = 14
        y = max(12, self.height() - self._emoji_popup.height() - 68)
        self._emoji_popup.move(x, y)
        self._emoji_popup.setVisible(True)
        self._emoji_popup.raise_()
        fade_in(self._emoji_popup, duration=MOTION["fast_ms"])

    def _insert_emoji(self, emoji: str) -> None:
        self.msg_entry.insert(emoji)
        self._emoji_popup.setVisible(False)
        self.msg_entry.setFocus()

    def clear_composer(self) -> None:
        self._stop_typing()
        self._emoji_popup.setVisible(False)

    def show_transfer_progress(self, label: str, pct: int) -> None:
        clamped = max(0, min(100, int(pct)))
        self.transfer_label.setText(label)
        self.transfer_progress.setValue(clamped)
        self.transfer_bar.setVisible(True)

    def hide_transfer_progress(self) -> None:
        self.transfer_bar.setVisible(False)
        self.transfer_progress.setValue(0)

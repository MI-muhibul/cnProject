"""Cosmos-styled PySide6 message bubbles, system pills, attachments, and reactions."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from client.ui.icons import svg_icon, svg_pixmap
from client.ui.theme import (
    PALETTES,
    create_avatar_pixmap,
    format_local_msg_time,
    initials_for,
    make_font,
)
from shared.config import QUICK_REACTIONS
from shared.design_tokens import AVATAR_SIZES, ICON_SIZES, RADII
from shared.protocol import format_bytes


class SystemPill(QWidget):
    """Centered pill for join/leave/room/admin announcements."""

    def __init__(
        self, text: str, timestamp: str = "", level: str = "info", mode: str = "light"
    ) -> None:
        super().__init__()
        p = PALETTES[mode]
        is_admin = level == "admin"
        bg = p["sys_admin_bg"] if is_admin else p["sys_bg"]
        fg = p["admin"] if is_admin else p["text_secondary"]

        outer = QHBoxLayout(self)
        outer.setContentsMargins(16, 4, 16, 4)
        outer.addStretch(1)

        pill_frame = QFrame()
        pill_frame.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border-radius: {RADII['md']}px; }}"
        )
        p_lay = QHBoxLayout(pill_frame)
        p_lay.setContentsMargins(14, 6, 14, 6)
        p_lay.setSpacing(0)

        label_text = f"{text}  •  {timestamp}" if timestamp else text
        pill = QLabel(label_text)
        pill.setFont(make_font(9, bold=is_admin))
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pill.setWordWrap(len(label_text) > 56)
        pill.setMaximumWidth(480)
        pill.setStyleSheet(f"color: {fg}; background: transparent;")
        p_lay.addWidget(pill)

        outer.addWidget(pill_frame)
        outer.addStretch(1)


class MessageBubble(QWidget):
    """Rounded Cosmos-style chat bubble supporting text, files, images, and reactions."""

    react_clicked = Signal(str, str)
    file_download_requested = Signal(str, str)
    retry_requested = Signal(dict)

    def __init__(
        self,
        msg_data: dict[str, Any],
        is_me: bool,
        mode: str = "light",
        grouped: bool = False,
    ) -> None:
        super().__init__()
        self.msg_data = msg_data
        self.msg_id = str(msg_data.get("msg_id", ""))
        self.is_me = is_me
        self._mode = mode
        self._picker_widget: QFrame | None = None

        p = PALETTES[mode]
        sender = str(msg_data.get("sender") or msg_data.get("from", "Unknown"))
        role = str(msg_data.get("role", "user"))
        avatar_color = str(msg_data.get("avatar_color", "#0084FF"))
        timestamp = format_local_msg_time(msg_data)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 1 if grouped else 6, 14, 2)
        root.setSpacing(3)

        line = QHBoxLayout()
        line.setSpacing(8)
        if is_me:
            line.addStretch(1)

        if not is_me:
            if grouped:
                av_spacer = QWidget()
                av_spacer.setFixedSize(AVATAR_SIZES["sm"], AVATAR_SIZES["sm"])
                line.addWidget(av_spacer, 0, Qt.AlignmentFlag.AlignBottom)
            else:
                av = QLabel()
                av.setFixedSize(AVATAR_SIZES["sm"], AVATAR_SIZES["sm"])
                av.setPixmap(
                    create_avatar_pixmap(
                        initials_for(sender), avatar_color, size=AVATAR_SIZES["sm"], online_dot=False
                    )
                )
                line.addWidget(av, 0, Qt.AlignmentFlag.AlignBottom)

        col = QVBoxLayout()
        col.setSpacing(3)

        if not is_me and not grouped:
            name_row = QHBoxLayout()
            name_row.setSpacing(6)
            name_lbl = QLabel(sender)
            name_lbl.setObjectName("MutedLabel")
            name_lbl.setFont(make_font(9, bold=True))
            name_row.addWidget(name_lbl)
            if role == "admin":
                adm = QLabel("ADMIN")
                adm.setFont(make_font(7, bold=True))
                adm.setStyleSheet(
                    f"background-color: {p['admin']}; color: {p['admin_text']}; "
                    f"border-radius: {RADII['sm']}px; padding: 1px 5px;"
                )
                name_row.addWidget(adm)
            name_row.addStretch(1)
            col.addLayout(name_row)

        bubble_row = QHBoxLayout()
        bubble_row.setSpacing(4)

        react_btn = QPushButton()
        react_btn.setFixedSize(26, 26)
        react_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        react_btn.setIcon(svg_icon("smile", p["text_secondary"], ICON_SIZES["sm"]))
        react_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border-radius: {RADII['md']}px; }}"
            f"QPushButton:hover {{ background-color: {p['bg_hover']}; }}"
        )
        react_btn.clicked.connect(self._toggle_picker)

        is_file = "filename" in msg_data and (
            "data_b64" in msg_data or "file_id" in msg_data
        )
        raw_text = str(msg_data.get("text", "")).strip()
        is_emoji_only = (
            not is_file
            and 1 <= len(raw_text) <= 6
            and all(ord(ch) > 0x2000 or ch.isspace() for ch in raw_text)
            and bool(raw_text)
        )

        bubble = QFrame()
        bubble.setMaximumWidth(420)
        if is_emoji_only:
            bg = "transparent"
            fg = p["text_primary"]
        else:
            bg = p["bubble_out"] if is_me else p["bubble_in"]
            fg = p["bubble_out_text"] if is_me else p["bubble_in_text"]
        bubble.setStyleSheet(
            f"QFrame#BubbleFrame {{ background-color: {bg}; border-radius: {RADII['lg']}px; }}"
        )
        bubble.setObjectName("BubbleFrame")

        b_layout = QVBoxLayout(bubble)
        b_layout.setContentsMargins(6 if is_emoji_only else 14, 4 if is_emoji_only else 9, 6 if is_emoji_only else 14, 4 if is_emoji_only else 7)
        b_layout.setSpacing(5)

        self._populate_content(b_layout, msg_data, fg, timestamp, p, is_emoji_only=is_emoji_only)

        if is_me:
            bubble_row.addWidget(react_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            bubble_row.addWidget(bubble)
        else:
            bubble_row.addWidget(bubble)
            bubble_row.addWidget(react_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            bubble_row.addStretch(1)

        col.addLayout(bubble_row)

        self.reactions_row = QHBoxLayout()
        self.reactions_row.setSpacing(4)
        if is_me:
            self.reactions_row.setAlignment(Qt.AlignmentFlag.AlignRight)
        col.addLayout(self.reactions_row)

        line.addLayout(col)
        if not is_me:
            line.addStretch(1)

        root.addLayout(line)

        # Inline reaction picker container (hidden until clicked)
        self._picker_host = QHBoxLayout()
        self._picker_host.setAlignment(
            Qt.AlignmentFlag.AlignRight if is_me else Qt.AlignmentFlag.AlignLeft
        )
        root.addLayout(self._picker_host)

        self.update_reactions(msg_data.get("reactions", {}))

    def _populate_content(
        self,
        layout: QVBoxLayout,
        msg_data: dict[str, Any],
        fg: str,
        timestamp: str,
        p: dict[str, str],
        is_emoji_only: bool = False,
    ) -> None:
        is_file = "filename" in msg_data and (
            "data_b64" in msg_data or "file_id" in msg_data
        )
        if is_file:
            filename = str(msg_data.get("filename", "file"))
            file_id = str(msg_data.get("file_id", ""))
            file_size = int(msg_data.get("file_size", 0))
            mime_type = str(msg_data.get("mime_type", ""))
            caption = str(msg_data.get("caption", "")).strip()
            preview_bytes = self._decode_bytes(msg_data.get("thumb_b64", "") or "")

            if mime_type.startswith("image/") and preview_bytes:
                pm = QPixmap()
                if pm.loadFromData(preview_bytes):
                    scaled = pm.scaled(
                        240,
                        170,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    img_lbl = QLabel()
                    img_lbl.setPixmap(scaled)
                    layout.addWidget(img_lbl)

            file_card = QFrame()
            card_bg = p["bg_surface"]
            file_card.setStyleSheet(
                f"background-color: {card_bg}; border-radius: {RADII['md']}px; padding: 4px;"
            )
            fc = QHBoxLayout(file_card)
            fc.setContentsMargins(8, 6, 8, 6)
            fc.setSpacing(8)

            f_icon = QLabel()
            f_icon.setPixmap(svg_pixmap("file", fg, ICON_SIZES["md"]))
            fc.addWidget(f_icon)

            f_info = QLabel(f"{filename}\n{format_bytes(file_size)}")
            f_info.setFont(make_font(9, bold=True))
            f_info.setStyleSheet(f"color: {fg}; background: transparent;")
            fc.addWidget(f_info, 1)

            save_btn = QPushButton("Save")
            save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            save_btn.setStyleSheet(
                f"background-color: {p['bg_surface']}; color: {p['text_primary']}; "
                f"border-radius: {RADII['sm']}px; padding: 4px 10px; font-size: 11px; font-weight: 600;"
            )
            save_btn.clicked.connect(
                lambda: self._handle_save(filename, file_id)
            )
            fc.addWidget(save_btn)
            layout.addWidget(file_card)

            if caption:
                cap_lbl = QLabel(caption)
                cap_lbl.setWordWrap(True)
                cap_lbl.setFont(make_font(10))
                cap_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                cap_lbl.setStyleSheet(f"color: {fg}; background: transparent;")
                layout.addWidget(cap_lbl)
        else:
            txt_lbl = QLabel(str(msg_data.get("text", "")))
            txt_lbl.setWordWrap(True)
            txt_lbl.setFont(make_font(24 if is_emoji_only else 10))
            txt_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            txt_lbl.setStyleSheet(f"color: {fg}; background: transparent;")
            layout.addWidget(txt_lbl)

        if self.is_me and msg_data.get("_failed"):
            fail_row = QHBoxLayout()
            fail_row.setContentsMargins(0, 2, 0, 0)
            fail_row.addStretch(1)
            retry_btn = QPushButton("Failed · Retry")
            retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            retry_btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {p['danger']}; border: none; "
                f"font-size: 11px; font-weight: 700; text-decoration: underline; padding: 0; }}"
            )
            retry_btn.clicked.connect(lambda: self.retry_requested.emit(self.msg_data))
            fail_row.addWidget(retry_btn)
            layout.addLayout(fail_row)
        else:
            if self.is_me:
                footer = f"{timestamp}  •  Delivered later" if msg_data.get("offline_queued") else f"{timestamp}  ✓✓"
            else:
                footer = timestamp
            meta_fg = p["text_secondary"] if is_emoji_only else (p["bubble_out_meta"] if self.is_me else p["bubble_in_meta"])
            meta_lbl = QLabel(footer)
            meta_lbl.setFont(make_font(8))
            meta_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
            meta_lbl.setStyleSheet(f"color: {meta_fg}; background: transparent;")
            layout.addWidget(meta_lbl)

    @staticmethod
    def _decode_bytes(data_b64: str) -> bytes:
        try:
            return base64.b64decode(data_b64.encode("ascii"))
        except Exception:
            return b""

    def _handle_save(self, filename: str, file_id: str) -> None:
        if file_id:
            self.file_download_requested.emit(file_id, filename)
        else:
            QMessageBox.warning(self, "Save File", "Attachment data is unavailable.")

    def _toggle_picker(self) -> None:
        if self._picker_widget is not None:
            self._picker_widget.deleteLater()
            self._picker_widget = None
            return

        p = PALETTES[self._mode]
        picker = QFrame()
        picker.setStyleSheet(
            f"background-color: {p['bg_surface']}; border: 1px solid {p['border']}; border-radius: {RADII['lg']}px;"
        )
        row = QHBoxLayout(picker)
        row.setContentsMargins(6, 4, 6, 4)
        row.setSpacing(2)
        for em in QUICK_REACTIONS:
            btn = QPushButton(em)
            btn.setFixedSize(28, 28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; border-radius: 14px; font-size: 14px; }}"
                f"QPushButton:hover {{ background-color: {p['bg_hover']}; }}"
            )
            btn.clicked.connect(lambda _=False, e=em: self._pick_emoji(e))
            row.addWidget(btn)
        self._picker_host.addWidget(picker)
        self._picker_widget = picker

    def _pick_emoji(self, emoji: str) -> None:
        if self._picker_widget is not None:
            self._picker_widget.deleteLater()
            self._picker_widget = None
        if self.msg_id:
            self.react_clicked.emit(self.msg_id, emoji)

    def update_reactions(self, reactions: dict[str, list[str]]) -> None:
        while self.reactions_row.count():
            item = self.reactions_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not reactions:
            return
        p = PALETTES[self._mode]
        for emoji, users in reactions.items():
            if not users:
                continue
            pill = QPushButton(f"{emoji} {len(users)}")
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.setFixedHeight(22)
            pill.setStyleSheet(
                f"QPushButton {{ background-color: {p['bg_surface']}; color: {p['text_primary']}; "
                f"border: 1px solid {p['border']}; border-radius: 11px; padding: 0px 8px; font-size: 11px; }}"
                f"QPushButton:hover {{ background-color: {p['bg_hover']}; }}"
            )
            pill.clicked.connect(lambda _=False, e=emoji: self.react_clicked.emit(self.msg_id, e))
            self.reactions_row.addWidget(pill)

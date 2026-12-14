"""Cosmos-style PySide6 left sidebar with O(1) incremental row updates and SVG icons."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from client.ui.animations import animate_width
from client.ui.icons import svg_icon
from client.ui.theme import PALETTES, create_avatar_pixmap, initials_for, make_font
from shared.design_tokens import AVATAR_SIZES, ICON_SIZES, RADII
from shared.config import AVATAR_COLORS

ConversationKey = tuple[str, str]


class _SidebarRow(QFrame):
    """Clickable conversation row with avatar, title, preview, time, and unread pill."""

    clicked = Signal(str, str)

    def __init__(
        self,
        conv_type: str,
        target: str,
        title: str,
        fallback: str,
        avatar_text: str,
        avatar_color: str,
        online_dot: bool,
        badge: str | None,
        mode: str,
    ) -> None:
        super().__init__()
        self.conv_type = conv_type
        self.target = target
        self.fallback = fallback
        self._avatar_text = avatar_text
        self._avatar_color = avatar_color
        self._online_dot = online_dot
        self._mode = mode
        self._is_active = False
        self._unread = 0

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(62)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(10)

        self.av_lbl = QLabel()
        self.av_lbl.setFixedSize(AVATAR_SIZES["lg"], AVATAR_SIZES["lg"])
        row.addWidget(self.av_lbl)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.title_lbl = QLabel(title)
        self.title_lbl.setFont(make_font(10, bold=True))
        top.addWidget(self.title_lbl, 1)

        if badge:
            b = QLabel(badge)
            b.setFont(make_font(7, bold=True))
            b.setStyleSheet(
                f"background-color: {PALETTES[mode]['admin']}; color: {PALETTES[mode]['admin_text']}; "
                f"border-radius: {RADII['sm']}px; padding: 1px 5px;"
            )
            top.addWidget(b)

        self.ts_lbl = QLabel("")
        self.ts_lbl.setObjectName("MutedLabel")
        self.ts_lbl.setFont(make_font(8))
        top.addWidget(self.ts_lbl)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.sub_lbl = QLabel(fallback)
        self.sub_lbl.setObjectName("MutedLabel")
        self.sub_lbl.setFont(make_font(9))
        bottom.addWidget(self.sub_lbl, 1)

        self.badge_lbl = QLabel("")
        self.badge_lbl.setFont(make_font(8, bold=True))
        self.badge_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge_lbl.setFixedHeight(18)
        self.badge_lbl.setMinimumWidth(20)
        self.badge_lbl.setVisible(False)
        bottom.addWidget(self.badge_lbl)

        text_col.addLayout(top)
        text_col.addLayout(bottom)
        row.addLayout(text_col, 1)

        self.set_theme_mode(mode)

    def set_theme_mode(self, mode: str) -> None:
        self._mode = mode
        p = PALETTES[mode]
        self.av_lbl.setPixmap(
            create_avatar_pixmap(
                self._avatar_text,
                self._avatar_color,
                size=AVATAR_SIZES["lg"],
                online_dot=self._online_dot,
                ring_hex=p["bg_surface"],
                online_hex=p["online"],
            )
        )
        self.badge_lbl.setStyleSheet(
            f"background-color: {p['btn_primary']}; color: {p['btn_primary_text']}; "
            f"border-radius: {RADII['sm']}px; padding: 0px 6px;"
        )
        self._apply_bg()

    def _apply_bg(self) -> None:
        p = PALETTES[self._mode]
        bg = p["bg_active_row"] if self._is_active else "transparent"
        self.setStyleSheet(
            f"_SidebarRow {{ background-color: {bg}; border-radius: {RADII['md']}px; }}"
            f"_SidebarRow:hover {{ background-color: {p['bg_hover']}; }}"
        )

    def update_state(
        self,
        preview_pair: tuple[str, str] | None,
        unread: int,
        is_active: bool | None = None,
    ) -> None:
        if is_active is not None:
            self._is_active = is_active
            self._apply_bg()

        self._unread = unread
        preview, ts = preview_pair if preview_pair else (self.fallback, "")
        font = make_font(9, bold=unread > 0)
        self.sub_lbl.setFont(font)
        elided = self.sub_lbl.fontMetrics().elidedText(
            preview, Qt.TextElideMode.ElideRight, 168
        )
        self.sub_lbl.setText(elided)
        self.ts_lbl.setText(ts)

        if unread > 0:
            self.badge_lbl.setText(str(min(unread, 99)))
            self.badge_lbl.setVisible(True)
        else:
            self.badge_lbl.setVisible(False)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.conv_type, self.target)
        super().mousePressEvent(event)


class Sidebar(QFrame):
    """Left Messenger rail listing rooms and active online peers."""

    conversation_selected = Signal(str, str)
    create_room_requested = Signal(str)
    theme_toggle_requested = Signal()
    disconnect_requested = Signal()

    PANEL_WIDTH = 296

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("Sidebar")
        self.setMinimumWidth(self.PANEL_WIDTH)
        self.setMaximumWidth(self.PANEL_WIDTH)
        self._expanded = True

        self._mode = "light"
        self.my_nickname = ""
        self.my_role = "user"
        self.my_color = "#0084FF"
        self.active_conv: ConversationKey = ("room", "General")
        self.rooms: list[str] = []
        self.users: list[dict[str, Any]] = []
        self.unread_counts: dict[ConversationKey, int] = {}
        self.last_previews: dict[ConversationKey, tuple[str, str]] = {}
        self._rows: dict[ConversationKey, _SidebarRow] = {}
        self._last_structure_sig: tuple[Any, ...] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)

        # Header
        top = QHBoxLayout()
        title = QLabel("Chats")
        title.setFont(make_font(18, bold=True))
        top.addWidget(title, 1)

        self.theme_btn = QPushButton()
        self.theme_btn.setObjectName("IconBtn")
        self.theme_btn.setFixedSize(34, 34)
        self.theme_btn.setToolTip("Toggle Light / Dark theme")
        self.theme_btn.clicked.connect(self.theme_toggle_requested.emit)
        top.addWidget(self.theme_btn)

        self.new_room_btn = QPushButton()
        self.new_room_btn.setObjectName("IconBtn")
        self.new_room_btn.setFixedSize(34, 34)
        self.new_room_btn.setToolTip("Create Room")
        self.new_room_btn.clicked.connect(self._prompt_create_room)
        top.addWidget(self.new_room_btn)

        self.logout_btn = QPushButton()
        self.logout_btn.setObjectName("IconBtn")
        self.logout_btn.setFixedSize(34, 34)
        self.logout_btn.setToolTip("Disconnect")
        self.logout_btn.clicked.connect(self.disconnect_requested.emit)
        top.addWidget(self.logout_btn)

        root.addLayout(top)

        # Profile strip
        profile = QFrame()
        profile.setObjectName("ProfileStrip")
        p_layout = QHBoxLayout(profile)
        p_layout.setContentsMargins(10, 8, 10, 8)
        p_layout.setSpacing(10)

        self.my_av_lbl = QLabel()
        self.my_av_lbl.setFixedSize(34, 34)
        p_layout.addWidget(self.my_av_lbl)

        self.my_name_lbl = QLabel("")
        self.my_name_lbl.setFont(make_font(10, bold=True))
        p_layout.addWidget(self.my_name_lbl, 1)

        self.my_role_badge = QLabel("ADMIN")
        self.my_role_badge.setFont(make_font(8, bold=True))
        self.my_role_badge.setVisible(False)
        p_layout.addWidget(self.my_role_badge)

        root.addWidget(profile)

        # Search bar
        self.search_entry = QLineEdit()
        self.search_entry.setPlaceholderText("Search chats")
        self.search_entry.textChanged.connect(lambda _t: self._rebuild_list())
        root.addWidget(self.search_entry)

        # Scroll area
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_container = QWidget()
        self.list_container.setObjectName("SidebarScrollHost")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 2, 0, 8)
        self.list_layout.setSpacing(3)
        self.list_layout.addStretch(1)
        scroll.setWidget(self.list_container)
        root.addWidget(scroll, 1)

        self.set_theme_mode("light")

    def toggle_animated(self) -> None:
        if self._expanded:
            self._expanded = False
            animate_width(
                self,
                self.width(),
                0,
                duration=210,
                on_finished=lambda: self.setVisible(False),
            )
        else:
            self._expanded = True
            self.setVisible(True)
            animate_width(self, 0, self.PANEL_WIDTH, duration=210)

    def set_theme_mode(self, mode: str) -> None:
        self._mode = mode
        p = PALETTES[mode]
        fg = p["text_primary"]
        self.theme_btn.setIcon(svg_icon("sun" if mode == "dark" else "moon", fg, ICON_SIZES["sm"]))
        self.new_room_btn.setIcon(svg_icon("plus", fg, ICON_SIZES["sm"]))
        self.logout_btn.setIcon(svg_icon("logout", fg, ICON_SIZES["sm"]))
        self.my_role_badge.setStyleSheet(
            f"background-color: {p['admin']}; color: {p['admin_text']}; border-radius: {RADII['sm']}px; padding: 2px 6px;"
        )
        if self.my_nickname:
            self.my_av_lbl.setPixmap(
                create_avatar_pixmap(
                    initials_for(self.my_nickname),
                    self.my_color,
                    size=AVATAR_SIZES["md"],
                    online_dot=True,
                    ring_hex=p["bg_card"],
                    online_hex=p["online"],
                )
            )
        for row in self._rows.values():
            row.set_theme_mode(mode)

    def set_profile(self, nickname: str, role: str, avatar_color: str) -> None:
        self.my_nickname = nickname
        self.my_role = role
        self.my_color = avatar_color
        self.my_name_lbl.setText(nickname)
        self.my_role_badge.setVisible(role == "admin")
        self.my_av_lbl.setPixmap(
            create_avatar_pixmap(
                initials_for(nickname),
                avatar_color,
                size=AVATAR_SIZES["md"],
                online_dot=True,
                ring_hex=PALETTES[self._mode]["bg_card"],
                online_hex=PALETTES[self._mode]["online"],
            )
        )

    def update_data(
        self,
        rooms: list[str],
        users: list[dict[str, Any]],
        active_conv: ConversationKey,
        unread_counts: dict[ConversationKey, int],
        last_previews: dict[ConversationKey, tuple[str, str]],
    ) -> None:
        self.rooms = list(rooms)
        self.users = list(users)
        self.active_conv = active_conv
        self.unread_counts = dict(unread_counts)
        self.last_previews = dict(last_previews)

        sig = (
            tuple(self.rooms),
            tuple(
                (u["nickname"], u.get("role", "user"), u.get("avatar_color", ""))
                for u in self.users
            ),
        )
        if sig != self._last_structure_sig:
            self._last_structure_sig = sig
            self._rebuild_list()
        else:
            self.refresh_all_rows()

    def refresh_all_rows(self) -> None:
        for key in list(self._rows.keys()):
            self.update_row(
                key,
                self.last_previews.get(key),
                self.unread_counts.get(key, 0),
                is_active=(
                    self.active_conv[0] == key[0]
                    and self.active_conv[1].lower() == key[1].lower()
                ),
            )

    def update_row(
        self,
        key: ConversationKey,
        preview_pair: tuple[str, str] | None,
        unread: int,
        is_active: bool | None = None,
    ) -> bool:
        if preview_pair is not None:
            self.last_previews[key] = preview_pair
        self.unread_counts[key] = unread

        row = self._rows.get(key)
        if row is None:
            row = next(
                (
                    v
                    for k, v in self._rows.items()
                    if k[0] == key[0] and k[1].lower() == key[1].lower()
                ),
                None,
            )
        if row is None:
            return False
        row.update_state(preview_pair, unread, is_active=is_active)
        return True

    def _prompt_create_room(self) -> None:
        name, ok = QInputDialog.getText(
            self, "Create Room", "Enter new chat room name (e.g. Project Team):"
        )
        if ok and name.strip():
            self.create_room_requested.emit(name.strip())

    def _rebuild_list(self) -> None:
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._rows.clear()

        query = self.search_entry.text().strip().lower()

        rooms_hdr = QLabel("ROOMS")
        rooms_hdr.setObjectName("SectionLabel")
        self.list_layout.insertWidget(self.list_layout.count() - 1, rooms_hdr)

        for idx, room in enumerate(self.rooms):
            if query and query not in room.lower():
                continue
            key: ConversationKey = ("room", room)
            color = AVATAR_COLORS[idx % len(AVATAR_COLORS)]
            row = _SidebarRow(
                conv_type="room",
                target=room,
                title=f"# {room}",
                fallback="Tap to open room",
                avatar_text="#",
                avatar_color=color,
                online_dot=False,
                badge=None,
                mode=self._mode,
            )
            row.clicked.connect(self.conversation_selected.emit)
            row.update_state(
                self.last_previews.get(key),
                self.unread_counts.get(key, 0),
                is_active=(
                    self.active_conv[0] == "room"
                    and self.active_conv[1].lower() == room.lower()
                ),
            )
            self._rows[key] = row
            self.list_layout.insertWidget(self.list_layout.count() - 1, row)

        peers = [
            u
            for u in self.users
            if u["nickname"].lower() != self.my_nickname.lower()
            and (not query or query in u["nickname"].lower())
        ]

        peers_hdr = QLabel(f"ACTIVE NOW ({len(peers)})")
        peers_hdr.setObjectName("SectionLabel")
        peers_hdr.setContentsMargins(0, 10, 0, 0)
        self.list_layout.insertWidget(self.list_layout.count() - 1, peers_hdr)

        if not peers:
            empty = QLabel("No other users online yet")
            empty.setObjectName("MutedLabel")
            empty.setFont(make_font(9))
            empty.setContentsMargins(6, 4, 0, 0)
            self.list_layout.insertWidget(self.list_layout.count() - 1, empty)
            return

        for user in peers:
            nick = user["nickname"]
            key = ("dm", nick)
            row = _SidebarRow(
                conv_type="dm",
                target=nick,
                title=nick,
                fallback="Direct message",
                avatar_text=initials_for(nick),
                avatar_color=user.get("avatar_color", "#0084FF"),
                online_dot=True,
                badge="ADMIN" if user.get("role") == "admin" else None,
                mode=self._mode,
            )
            row.clicked.connect(self.conversation_selected.emit)
            row.update_state(
                self.last_previews.get(key),
                self.unread_counts.get(key, 0),
                is_active=(
                    self.active_conv[0] == "dm"
                    and self.active_conv[1].lower() == nick.lower()
                ),
            )
            self._rows[key] = row
            self.list_layout.insertWidget(self.list_layout.count() - 1, row)

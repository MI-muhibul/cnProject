"""Cosmos-styled PySide6 collapsible right drawer: Members, TCP Inspector & Admin."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontDatabase, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from client.ui.animations import animate_width
from client.ui.icons import svg_icon
from client.ui.theme import PALETTES, create_avatar_pixmap, initials_for, make_font
from shared.config import DEFAULT_HTTP_PORT
from shared.design_tokens import AVATAR_SIZES, ICON_SIZES, RADII
from shared.protocol import format_bytes
from shared.qr_utils import NO_LAN_MESSAGE, build_join_url, render_qr_png_bytes


class InfoPanel(QFrame):
    """Right-hand animated drawer with Members, Network Inspector, and Admin tabs."""

    start_dm_requested = Signal(str)
    ping_requested = Signal()
    admin_kick_requested = Signal(str, str)
    admin_ban_requested = Signal(str, str)
    admin_unban_requested = Signal(str)
    admin_announce_requested = Signal(str)
    refresh_bans_requested = Signal()

    PANEL_WIDTH = 310

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("InfoPanel")
        self.setMinimumWidth(self.PANEL_WIDTH)
        self.setMaximumWidth(self.PANEL_WIDTH)

        self._mode = "light"
        self._expanded = True
        self._my_nickname = ""
        self._my_role = "user"
        self._users: list[dict[str, Any]] = []
        self._bans: list[dict[str, Any]] = []
        self._admin_tab_added = False

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 14, 12, 12)
        root.setSpacing(10)

        hdr = QLabel("Conversation Info")
        hdr.setFont(make_font(12, bold=True))
        root.addWidget(hdr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # 1. Members tab
        self.members_tab = QWidget()
        self.members_tab.setObjectName("TabPage")
        m_root = QVBoxLayout(self.members_tab)
        m_root.setContentsMargins(0, 8, 0, 0)
        m_scroll = QScrollArea()
        m_scroll.setWidgetResizable(True)
        self.members_host = QWidget()
        self.members_host.setObjectName("MembersScrollHost")
        self.members_layout = QVBoxLayout(self.members_host)
        self.members_layout.setContentsMargins(0, 0, 0, 0)
        self.members_layout.setSpacing(6)
        self.members_layout.addStretch(1)
        m_scroll.setWidget(self.members_host)
        m_root.addWidget(m_scroll)
        self.tabs.addTab(self.members_tab, "Members")

        # 2. Network tab
        self.network_tab = QWidget()
        self.network_tab.setObjectName("TabPage")
        n_root = QVBoxLayout(self.network_tab)
        n_root.setContentsMargins(0, 8, 0, 0)
        n_root.setSpacing(8)

        card = QFrame()
        card.setObjectName("TelemetryCard")
        grid = QGridLayout(card)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setVerticalSpacing(4)

        card_hdr = QLabel("TCP Socket Telemetry")
        card_hdr.setFont(make_font(10, bold=True))
        grid.addWidget(card_hdr, 0, 0, 1, 2)

        self._net_labels: dict[str, QLabel] = {}
        fields = [
            ("state", "State"),
            ("local", "Local Addr"),
            ("remote", "Remote Addr"),
            ("proto", "Transport"),
            ("framing", "Framing"),
            ("rtt", "Latency (RTT)"),
            ("tx", "Sent (TX)"),
            ("rx", "Received (RX)"),
        ]
        for idx, (key, title) in enumerate(fields, start=1):
            k_lbl = QLabel(title)
            k_lbl.setObjectName("MutedLabel")
            k_lbl.setFont(make_font(9))
            v_lbl = QLabel("--")
            v_lbl.setFont(
                QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
                if key in {"local", "remote", "rtt", "tx", "rx"}
                else make_font(9, bold=True)
            )
            v_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
            grid.addWidget(k_lbl, idx, 0)
            grid.addWidget(v_lbl, idx, 1)
            self._net_labels[key] = v_lbl

        self._net_labels["proto"].setText("TCP / IPv4")
        self._net_labels["framing"].setText("4B Len + JSON")
        n_root.addWidget(card)

        self.ping_btn = QPushButton("Ping Server (Measure RTT)")
        self.ping_btn.setObjectName("PrimaryPill")
        self.ping_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ping_btn.clicked.connect(self.ping_requested.emit)
        n_root.addWidget(self.ping_btn)

        # Compact QR join card reusing existing Network tab
        self.join_card = QFrame()
        self.join_card.setObjectName("TelemetryCard")
        j_layout = QVBoxLayout(self.join_card)
        j_layout.setContentsMargins(12, 10, 12, 10)
        j_layout.setSpacing(6)

        j_hdr = QLabel("Join via QR")
        j_hdr.setFont(make_font(10, bold=True))
        j_layout.addWidget(j_hdr)

        self._join_url: str | None = None
        self.join_qr_label = QLabel()
        self.join_qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.join_qr_label.setStyleSheet(
            f"background-color: {PALETTES['light']['bg_surface']}; border-radius: {RADII['sm']}px; padding: 6px;"
        )
        j_layout.addWidget(self.join_qr_label, 0, Qt.AlignmentFlag.AlignHCenter)

        self.join_url_label = QLabel()
        self.join_url_label.setObjectName("MutedLabel")
        self.join_url_label.setFont(make_font(8))
        self.join_url_label.setWordWrap(True)
        self.join_url_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.join_url_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        j_layout.addWidget(self.join_url_label)

        self.join_copy_btn = QPushButton("Copy link")
        self.join_copy_btn.setObjectName("SecondaryPill")
        self.join_copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.join_copy_btn.clicked.connect(self._copy_join_url)
        j_layout.addWidget(self.join_copy_btn)
        n_root.addWidget(self.join_card)

        self.update_join_qr()

        log_lbl = QLabel("LIVE WIRE FRAME LOG")
        log_lbl.setObjectName("SectionLabel")
        n_root.addWidget(log_lbl)

        self.frame_log = QPlainTextEdit()
        self.frame_log.setObjectName("FrameLog")
        self.frame_log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.frame_log.setReadOnly(True)
        n_root.addWidget(self.frame_log, 1)

        self.tabs.addTab(self.network_tab, "Network")

        # 3. Admin tab (created lazily when role == admin)
        self.admin_tab = QWidget()
        self.admin_tab.setObjectName("TabPage")
        self._build_admin_tab()

        self.set_theme_mode("light")

    def _build_admin_tab(self) -> None:
        a_root = QVBoxLayout(self.admin_tab)
        a_root.setContentsMargins(0, 8, 0, 0)
        a_root.setSpacing(8)

        mod_card = QFrame()
        mod_card.setObjectName("AdminCard")
        ml = QVBoxLayout(mod_card)
        ml.setContentsMargins(12, 10, 12, 10)
        ml.setSpacing(6)

        m_hdr = QLabel("Moderation")
        m_hdr.setFont(make_font(10, bold=True))
        ml.addWidget(m_hdr)

        self.mod_target = QLineEdit()
        self.mod_target.setPlaceholderText("Target nickname")
        ml.addWidget(self.mod_target)

        self.mod_reason = QLineEdit()
        self.mod_reason.setPlaceholderText("Reason (required for ban)")
        ml.addWidget(self.mod_reason)

        btn_row = QHBoxLayout()
        kick_btn = QPushButton("Kick")
        kick_btn.setObjectName("SecondaryPill")
        kick_btn.clicked.connect(self._kick_from_form)
        ban_btn = QPushButton("Ban")
        ban_btn.setObjectName("DangerPill")
        ban_btn.clicked.connect(self._ban_from_form)
        btn_row.addWidget(kick_btn)
        btn_row.addWidget(ban_btn)
        ml.addLayout(btn_row)
        a_root.addWidget(mod_card)

        ann_card = QFrame()
        ann_card.setObjectName("AdminCard")
        al = QVBoxLayout(ann_card)
        al.setContentsMargins(12, 10, 12, 10)
        al.setSpacing(6)

        self.announce_entry = QLineEdit()
        self.announce_entry.setPlaceholderText("Global announcement…")
        al.addWidget(self.announce_entry)

        ann_btn = QPushButton("Broadcast Announcement")
        ann_btn.setObjectName("PrimaryPill")
        ann_btn.clicked.connect(self._send_announce)
        al.addWidget(ann_btn)
        a_root.addWidget(ann_card)

        ban_hdr = QHBoxLayout()
        bl_lbl = QLabel("BANNED USERS")
        bl_lbl.setObjectName("SectionLabel")
        self.refresh_bans_btn = QPushButton("Refresh")
        self.refresh_bans_btn.setObjectName("SecondaryPill")
        self.refresh_bans_btn.clicked.connect(self.refresh_bans_requested.emit)
        ban_hdr.addWidget(bl_lbl, 1)
        ban_hdr.addWidget(self.refresh_bans_btn)
        a_root.addLayout(ban_hdr)

        b_scroll = QScrollArea()
        b_scroll.setWidgetResizable(True)
        self.bans_host = QWidget()
        self.bans_host.setObjectName("BansScrollHost")
        self.bans_layout = QVBoxLayout(self.bans_host)
        self.bans_layout.setContentsMargins(0, 0, 0, 0)
        self.bans_layout.setSpacing(6)
        self.bans_layout.addStretch(1)
        b_scroll.setWidget(self.bans_host)
        a_root.addWidget(b_scroll, 1)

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
        fg = PALETTES[mode]["text_primary"]
        self.tabs.setTabIcon(0, svg_icon("users", fg, 14))
        self.tabs.setTabIcon(1, svg_icon("activity", fg, 14))
        if self._admin_tab_added:
            self.tabs.setTabIcon(2, svg_icon("shield", fg, 14))
        self.update_members(self._users)

    def configure_user(self, nickname: str, role: str) -> None:
        self._my_nickname = nickname
        self._my_role = role
        if role == "admin" and not self._admin_tab_added:
            self.tabs.addTab(self.admin_tab, "Admin")
            self.tabs.setTabIcon(
                2, svg_icon("shield", PALETTES[self._mode]["text_primary"], 14)
            )
            self._admin_tab_added = True

    def _confirm_and_kick(self, target: str, reason: str) -> None:
        reply = QMessageBox.question(
            self, "Kick User", f"Kick {target} from the server?"
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.admin_kick_requested.emit(target, reason)

    def _confirm_and_ban(self, target: str, reason: str) -> None:
        if not reason.strip():
            QMessageBox.warning(
                self, "Reason Required", "Please provide a reason when banning a user."
            )
            return
        reply = QMessageBox.question(
            self,
            "Ban User",
            f"Ban {target} permanently until unbanned?\nReason: {reason}",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.admin_ban_requested.emit(target, reason)

    def _kick_from_form(self) -> None:
        t = self.mod_target.text().strip()
        if t:
            self._confirm_and_kick(t, self.mod_reason.text().strip())

    def _ban_from_form(self) -> None:
        t = self.mod_target.text().strip()
        if t:
            self._confirm_and_ban(t, self.mod_reason.text().strip())

    def _send_announce(self) -> None:
        txt = self.announce_entry.text().strip()
        if txt:
            self.announce_entry.clear()
            self.admin_announce_requested.emit(txt)

    def update_members(self, users: list[dict[str, Any]]) -> None:
        self._users = list(users)
        while self.members_layout.count() > 1:
            item = self.members_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        p = PALETTES[self._mode]
        for u in self._users:
            nick = str(u["nickname"])
            role = str(u.get("role", "user"))
            color = str(u.get("avatar_color", "#0084FF"))
            is_self = nick.lower() == self._my_nickname.lower()

            card = QFrame()
            card.setObjectName("ProfileStrip")
            row = QHBoxLayout(card)
            row.setContentsMargins(8, 6, 8, 6)
            row.setSpacing(8)

            av = QLabel()
            av.setFixedSize(AVATAR_SIZES["sm"], AVATAR_SIZES["sm"])
            av.setPixmap(
                create_avatar_pixmap(
                    initials_for(nick), color, size=AVATAR_SIZES["sm"], online_dot=True, ring_hex=p["bg_card"], online_hex=p["online"]
                )
            )
            row.addWidget(av)

            name_lbl = QLabel(f"{nick} (You)" if is_self else nick)
            name_lbl.setFont(make_font(9, bold=True))
            row.addWidget(name_lbl, 1)

            if role == "admin":
                b = QLabel("ADMIN")
                b.setFont(make_font(7, bold=True))
                b.setStyleSheet(
                    f"background-color: {p['admin']}; color: {p['admin_text']}; "
                    f"border-radius: {RADII['sm']}px; padding: 1px 5px;"
                )
                row.addWidget(b)

            if not is_self:
                dm_btn = QPushButton("DM")
                dm_btn.setObjectName("PrimaryPill")
                dm_btn.setMinimumHeight(28)
                dm_btn.setStyleSheet("padding: 3px 10px; font-size: 11px;")
                dm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                dm_btn.clicked.connect(lambda _=False, n=nick: self.start_dm_requested.emit(n))
                row.addWidget(dm_btn)

                if self._my_role == "admin" and role != "admin":
                    k_btn = QPushButton("Kick")
                    k_btn.setObjectName("SecondaryPill")
                    k_btn.setMinimumHeight(28)
                    k_btn.setStyleSheet("padding: 3px 10px; font-size: 11px;")
                    k_btn.clicked.connect(
                        lambda _=False, n=nick: self._confirm_and_kick(n, "")
                    )
                    b_btn = QPushButton("Ban")
                    b_btn.setObjectName("DangerPill")
                    b_btn.setMinimumHeight(28)
                    b_btn.setStyleSheet("padding: 3px 10px; font-size: 11px;")
                    b_btn.clicked.connect(
                        lambda _=False, n=nick: self._confirm_and_ban(
                            n, "Banned by administrator"
                        )
                    )
                    row.addWidget(k_btn)
                    row.addWidget(b_btn)

            self.members_layout.insertWidget(self.members_layout.count() - 1, card)

    def update_bans(self, bans: list[dict[str, Any]]) -> None:
        self._bans = list(bans)
        while self.bans_layout.count() > 1:
            item = self.bans_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not self._bans:
            lbl = QLabel("No banned users")
            lbl.setObjectName("MutedLabel")
            lbl.setFont(make_font(9))
            self.bans_layout.insertWidget(0, lbl)
            return

        for b in self._bans:
            nick = str(b.get("nickname", ""))
            reason = str(b.get("reason", ""))
            card = QFrame()
            card.setObjectName("ProfileStrip")
            row = QHBoxLayout(card)
            row.setContentsMargins(10, 6, 10, 6)

            info = QLabel(f"{nick}\n{reason}")
            info.setFont(make_font(9))
            row.addWidget(info, 1)

            unban_btn = QPushButton("Unban")
            unban_btn.setObjectName("PrimaryPill")
            unban_btn.setFixedHeight(26)
            unban_btn.clicked.connect(
                lambda _=False, n=nick: self.admin_unban_requested.emit(n)
            )
            row.addWidget(unban_btn)
            self.bans_layout.insertWidget(self.bans_layout.count() - 1, card)

    def update_network_stats(self, stats: dict[str, Any]) -> None:
        p = PALETTES[self._mode]
        connected = bool(stats.get("connected"))
        self._net_labels["state"].setText("ESTABLISHED" if connected else "CLOSED")
        self._net_labels["state"].setStyleSheet(
            f"color: {p['online'] if connected else p['danger']}; font-weight: 700;"
        )
        la = stats.get("local_addr")
        ra = stats.get("remote_addr")
        self._net_labels["local"].setText(f"{la[0]}:{la[1]}" if la else "--")
        self._net_labels["remote"].setText(f"{ra[0]}:{ra[1]}" if ra else "--")
        rtt = stats.get("last_rtt_ms")
        if isinstance(rtt, (int, float)) and 0.0 <= float(rtt) <= 60000.0:
            val = float(rtt)
            self._net_labels["rtt"].setText(f"{val:.2f} ms")
            rtt_color = (
                p["rtt_good"]
                if val < 100.0
                else p["rtt_warn"] if val < 300.0 else p["rtt_bad"]
            )
            self._net_labels["rtt"].setStyleSheet(f"color: {rtt_color}; font-weight: 700;")
        else:
            self._net_labels["rtt"].setText("--")
            self._net_labels["rtt"].setStyleSheet(f"color: {p['text_secondary']};")
        self._net_labels["tx"].setText(
            f"{stats.get('frames_sent', 0)} ({format_bytes(int(stats.get('bytes_sent', 0)))})"
        )
        self._net_labels["rx"].setText(
            f"{stats.get('frames_recv', 0)} ({format_bytes(int(stats.get('bytes_recv', 0)))})"
        )

        logs = stats.get("frame_logs", [])
        lines = [
            f"[{e['time']}] {e['dir']} {e['type']} ({e['bytes']} B)"
            for e in reversed(logs[-25:])
        ]
        self.frame_log.setPlainText("\n".join(lines))

    def _copy_join_url(self) -> None:
        if self._join_url:
            QApplication.clipboard().setText(self._join_url)

    def update_join_qr(
        self,
        server_host: str | None = None,
        http_port: int = DEFAULT_HTTP_PORT,
    ) -> None:
        url = build_join_url(host=server_host, port=http_port)
        self._join_url = url
        if url:
            pm = QPixmap()
            if pm.loadFromData(render_qr_png_bytes(url, scale=4, border=2)):
                scaled = pm.scaled(
                    132,
                    132,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
                self.join_qr_label.setPixmap(scaled)
                self.join_qr_label.setVisible(True)
            else:
                self.join_qr_label.clear()
                self.join_qr_label.setVisible(False)
            self.join_url_label.setText(url)
            self.join_copy_btn.setEnabled(True)
        else:
            self.join_qr_label.clear()
            self.join_qr_label.setVisible(False)
            self.join_url_label.setText(NO_LAN_MESSAGE)
            self.join_copy_btn.setEnabled(False)

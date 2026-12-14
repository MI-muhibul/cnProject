"""Cosmos-styled PySide6 Server Dashboard matching the TCP Messenger desktop client."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
from typing import Any

from aiohttp import web
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from client.ui.icons import logo_icon, logo_pixmap, svg_icon
from client.ui.theme import (
    PALETTES,
    build_palette,
    build_qss,
    create_avatar_pixmap,
    initials_for,
    make_font,
)
from run_web import start_public_tunnel, stop_public_tunnel
from server.tcp_server import TCPChatServer
from shared.config import (
    DEFAULT_BIND_HOST,
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PORT,
)
from shared.qr_utils import (
    NO_LAN_MESSAGE,
    build_join_url,
    get_lan_ipv4_addresses,
    render_qr_png_bytes,
)
from web.gateway import PUBLIC_URL_KEY, create_gateway_app


class _ServerBridge(QObject):
    """Thread-safe signal bridge from TCP server / tunnel threads to the Qt UI thread."""

    log_received = Signal(str)
    tunnel_url_ready = Signal(str)
    tunnel_status_changed = Signal(str)
    startup_failed = Signal(str)


class ServerDashboard(QMainWindow):
    """3-column Cosmos-inspired Server Control Center (Controls/QR, Live Log, Users/Rooms/Bans)."""

    def __init__(
        self,
        default_tcp_port: int = DEFAULT_PORT,
        default_http_port: int = DEFAULT_HTTP_PORT,
        admin_password: str | None = None,
        default_persist: bool = True,
        check_ip_bans: bool = False,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
        retention_days: int | None = None,
        auto_start: bool = False,
    ) -> None:
        super().__init__()
        self._mode = "light"
        self._running = False
        self._tcp_server: TCPChatServer | None = None
        self._gateway_app: web.Application | None = None
        self._web_loop: asyncio.AbstractEventLoop | None = None
        self._web_thread: threading.Thread | None = None
        self._tunnel_proc: subprocess.Popen[str] | None = None
        self._public_url = ""
        self._lan_url = ""
        self._show_pw = False
        self._check_ip_bans = check_ip_bans
        self._idle_timeout = float(idle_timeout)
        self._retention_days = retention_days

        if admin_password:
            self._admin_password = admin_password
        else:
            from run_server import resolve_admin_password

            self._admin_password, _ = resolve_admin_password(None)

        self.setWindowTitle("TCP Messenger Server — Control Center")
        self.setWindowIcon(logo_icon(64))
        self.resize(1220, 760)
        self.setMinimumSize(960, 620)

        self._bridge = _ServerBridge()
        self._bridge.log_received.connect(self._append_log)
        self._bridge.tunnel_url_ready.connect(self._on_tunnel_url)
        self._bridge.tunnel_status_changed.connect(self._on_tunnel_status)
        self._bridge.startup_failed.connect(self._on_startup_failed)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1200)
        self._refresh_timer.timeout.connect(self._refresh_runtime_state)

        root = QWidget()
        root.setObjectName("RootApp")
        self.setCentralWidget(root)
        ws_layout = QHBoxLayout(root)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(0)

        # ------------------------------------------------------------------
        # 1. Left Rail: Controls, Admin Password, Join & QR
        # ------------------------------------------------------------------
        self.left_rail = QFrame()
        self.left_rail.setObjectName("Sidebar")
        self.left_rail.setFixedWidth(316)
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_host = QWidget()
        left_host.setObjectName("SidebarScrollHost")
        left_col = QVBoxLayout(left_host)
        left_col.setContentsMargins(16, 14, 16, 16)
        left_col.setSpacing(12)

        # Brand header
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo_lbl = QLabel()
        logo_lbl.setPixmap(logo_pixmap(30))
        brand_row.addWidget(logo_lbl)
        brand_title = QLabel("TCP Server")
        brand_title.setFont(make_font(16, bold=True))
        brand_row.addWidget(brand_title, 1)
        self.theme_btn = QPushButton()
        self.theme_btn.setObjectName("IconBtn")
        self.theme_btn.setFixedSize(34, 34)
        self.theme_btn.setToolTip("Toggle Light / Dark theme")
        self.theme_btn.clicked.connect(self._toggle_theme)
        brand_row.addWidget(self.theme_btn)
        left_col.addLayout(brand_row)

        # Status + Start/Stop card
        ctrl_card = QFrame()
        ctrl_card.setObjectName("ProfileStrip")
        ctrl_lay = QVBoxLayout(ctrl_card)
        ctrl_lay.setContentsMargins(12, 12, 12, 12)
        ctrl_lay.setSpacing(10)

        status_row = QHBoxLayout()
        self.status_dot_lbl = QLabel("● Stopped")
        self.status_dot_lbl.setFont(make_font(10, bold=True))
        status_row.addWidget(self.status_dot_lbl, 1)
        ctrl_lay.addLayout(status_row)

        ports_grid = QGridLayout()
        ports_grid.setSpacing(8)
        tcp_lbl = QLabel("TCP Port")
        tcp_lbl.setObjectName("MutedLabel")
        tcp_lbl.setFont(make_font(9, bold=True))
        self.tcp_port_input = QLineEdit(str(default_tcp_port))
        web_lbl = QLabel("Web Port")
        web_lbl.setObjectName("MutedLabel")
        web_lbl.setFont(make_font(9, bold=True))
        self.web_port_input = QLineEdit(str(default_http_port))
        ports_grid.addWidget(tcp_lbl, 0, 0)
        ports_grid.addWidget(web_lbl, 0, 1)
        ports_grid.addWidget(self.tcp_port_input, 1, 0)
        ports_grid.addWidget(self.web_port_input, 1, 1)
        ctrl_lay.addLayout(ports_grid)

        self.public_check = QCheckBox("Public Internet (Other Networks / 4G)")
        self.public_check.setChecked(True)
        ctrl_lay.addWidget(self.public_check)

        self.persist_check = QCheckBox("SQLite & Disk Persistence")
        self.persist_check.setChecked(default_persist)
        ctrl_lay.addWidget(self.persist_check)

        self.start_stop_btn = QPushButton("Start Server")
        self.start_stop_btn.setObjectName("PrimaryPill")
        self.start_stop_btn.setFixedHeight(38)
        self.start_stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_stop_btn.clicked.connect(self._toggle_server)
        ctrl_lay.addWidget(self.start_stop_btn)
        left_col.addWidget(ctrl_card)

        # Admin password card
        pw_card = QFrame()
        pw_card.setObjectName("ProfileStrip")
        pw_lay = QVBoxLayout(pw_card)
        pw_lay.setContentsMargins(12, 10, 12, 10)
        pw_lay.setSpacing(6)
        pw_hdr = QLabel("ADMIN PASSWORD")
        pw_hdr.setObjectName("SectionLabel")
        pw_lay.addWidget(pw_hdr)
        pw_row = QHBoxLayout()
        self.pw_display = QLineEdit(self._admin_password)
        self.pw_display.setReadOnly(True)
        self.pw_display.setEchoMode(QLineEdit.EchoMode.Password)
        pw_row.addWidget(self.pw_display, 1)
        self.pw_eye_btn = QPushButton("Show")
        self.pw_eye_btn.setObjectName("SecondaryPill")
        self.pw_eye_btn.clicked.connect(self._toggle_pw_visibility)
        pw_row.addWidget(self.pw_eye_btn)
        self.pw_copy_btn = QPushButton("Copy")
        self.pw_copy_btn.setObjectName("SecondaryPill")
        self.pw_copy_btn.clicked.connect(
            lambda: self._copy_text(self._admin_password, "Admin password copied")
        )
        pw_row.addWidget(self.pw_copy_btn)
        pw_lay.addLayout(pw_row)
        left_col.addWidget(pw_card)

        # Join & QR card
        qr_card = QFrame()
        qr_card.setObjectName("ProfileStrip")
        qr_lay = QVBoxLayout(qr_card)
        qr_lay.setContentsMargins(12, 12, 12, 12)
        qr_lay.setSpacing(8)
        qr_hdr = QLabel("JOIN & QR (ANY NETWORK)")
        qr_hdr.setObjectName("SectionLabel")
        qr_lay.addWidget(qr_hdr)

        self.qr_lbl = QLabel()
        self.qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_lbl.setMinimumHeight(150)
        qr_lay.addWidget(self.qr_lbl)

        self.public_url_lbl = QLabel("Start server to generate Public & LAN URLs")
        self.public_url_lbl.setWordWrap(True)
        self.public_url_lbl.setFont(make_font(9, bold=True))
        self.public_url_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        qr_lay.addWidget(self.public_url_lbl)

        self.lan_url_lbl = QLabel("")
        self.lan_url_lbl.setObjectName("MutedLabel")
        self.lan_url_lbl.setWordWrap(True)
        self.lan_url_lbl.setFont(make_font(8))
        self.lan_url_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        qr_lay.addWidget(self.lan_url_lbl)

        self.copy_url_btn = QPushButton("Copy Join URL")
        self.copy_url_btn.setObjectName("SecondaryPill")
        self.copy_url_btn.setEnabled(False)
        self.copy_url_btn.clicked.connect(
            lambda: self._copy_text(self._public_url or self._lan_url, "Join URL copied")
        )
        qr_lay.addWidget(self.copy_url_btn)
        left_col.addWidget(qr_card)
        left_col.addStretch(1)

        left_scroll.setWidget(left_host)
        rail_outer = QVBoxLayout(self.left_rail)
        rail_outer.setContentsMargins(0, 0, 0, 0)
        rail_outer.addWidget(left_scroll)
        ws_layout.addWidget(self.left_rail)

        # ------------------------------------------------------------------
        # 2. Center Pane: Stat Cards, Announcement, Live Server Log
        # ------------------------------------------------------------------
        center = QWidget()
        c_layout = QVBoxLayout(center)
        c_layout.setContentsMargins(0, 0, 0, 0)
        c_layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("ChatHeader")
        header.setFixedHeight(64)
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(18, 10, 18, 10)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        h_title = QLabel("Server Dashboard")
        h_title.setFont(make_font(13, bold=True))
        h_sub = QLabel("Raw TCP Socket Server • aiohttp Web Gateway • Public Tunnel")
        h_sub.setObjectName("MutedLabel")
        h_sub.setFont(make_font(9))
        title_col.addWidget(h_title)
        title_col.addWidget(h_sub)
        h_lay.addLayout(title_col, 1)
        self.header_pill = QPushButton("● Offline")
        self.header_pill.setObjectName("RttPill")
        h_lay.addWidget(self.header_pill)
        c_layout.addWidget(header)

        body = QWidget()
        b_lay = QVBoxLayout(body)
        b_lay.setContentsMargins(16, 14, 16, 14)
        b_lay.setSpacing(12)

        # Stat cards row
        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self._stat_labels: dict[str, QLabel] = {}
        for key, label, initial in (
            ("state", "SERVER STATE", "Stopped"),
            ("users", "ONLINE USERS", "0"),
            ("rooms", "ACTIVE ROOMS", "0"),
            ("ports", "TCP / WEB PORTS", f"{default_tcp_port} / {default_http_port}"),
        ):
            card = QFrame()
            card.setObjectName("TelemetryCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(2)
            k_lbl = QLabel(label)
            k_lbl.setObjectName("SectionLabel")
            v_lbl = QLabel(initial)
            v_lbl.setFont(make_font(13, bold=True))
            cl.addWidget(k_lbl)
            cl.addWidget(v_lbl)
            stats_row.addWidget(card, 1)
            self._stat_labels[key] = v_lbl
        b_lay.addLayout(stats_row)

        # Global announcement bar
        ann_row = QHBoxLayout()
        ann_row.setSpacing(8)
        self.announce_input = QLineEdit()
        self.announce_input.setPlaceholderText("Broadcast global admin announcement to all rooms…")
        self.announce_input.returnPressed.connect(self._send_announcement)
        ann_row.addWidget(self.announce_input, 1)
        self.announce_btn = QPushButton("Announce")
        self.announce_btn.setObjectName("PrimaryPill")
        self.announce_btn.setEnabled(False)
        self.announce_btn.clicked.connect(self._send_announcement)
        ann_row.addWidget(self.announce_btn)
        b_lay.addLayout(ann_row)

        # Live log header + clear
        log_hdr_row = QHBoxLayout()
        log_hdr = QLabel("LIVE SERVER & TUNNEL LOG")
        log_hdr.setObjectName("SectionLabel")
        log_hdr_row.addWidget(log_hdr, 1)
        clear_log_btn = QPushButton("Clear Log")
        clear_log_btn.setObjectName("SecondaryPill")
        clear_log_btn.clicked.connect(lambda: self.log_view.clear())
        log_hdr_row.addWidget(clear_log_btn)
        b_lay.addLayout(log_hdr_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("FrameLog")
        self.log_view.setReadOnly(True)
        b_lay.addWidget(self.log_view, 1)

        c_layout.addWidget(body, 1)
        ws_layout.addWidget(center, 1)

        # ------------------------------------------------------------------
        # 3. Right Panel: Users, Rooms, Bans
        # ------------------------------------------------------------------
        self.right_panel = QFrame()
        self.right_panel.setObjectName("InfoPanel")
        self.right_panel.setFixedWidth(320)
        r_lay = QVBoxLayout(self.right_panel)
        r_lay.setContentsMargins(14, 14, 14, 14)
        r_lay.setSpacing(10)

        r_title = QLabel("Server Moderation")
        r_title.setFont(make_font(13, bold=True))
        r_lay.addWidget(r_title)

        self.tabs = QTabWidget()

        # Users tab
        users_tab = QWidget()
        users_tab.setObjectName("TabPage")
        ut_lay = QVBoxLayout(users_tab)
        ut_lay.setContentsMargins(0, 8, 0, 0)
        u_scroll = QScrollArea()
        u_scroll.setWidgetResizable(True)
        u_host = QWidget()
        u_host.setObjectName("MembersScrollHost")
        self.users_layout = QVBoxLayout(u_host)
        self.users_layout.setSpacing(6)
        self.users_layout.addStretch(1)
        u_scroll.setWidget(u_host)
        ut_lay.addWidget(u_scroll)
        self.tabs.addTab(users_tab, "Users")

        # Rooms tab
        rooms_tab = QWidget()
        rooms_tab.setObjectName("TabPage")
        rt_lay = QVBoxLayout(rooms_tab)
        rt_lay.setContentsMargins(0, 8, 0, 0)
        rt_lay.setSpacing(8)
        rm_add_row = QHBoxLayout()
        self.new_room_input = QLineEdit()
        self.new_room_input.setPlaceholderText("New room name…")
        self.new_room_input.returnPressed.connect(self._create_room)
        self.new_room_btn = QPushButton("Add")
        self.new_room_btn.setObjectName("PrimaryPill")
        self.new_room_btn.clicked.connect(self._create_room)
        rm_add_row.addWidget(self.new_room_input, 1)
        rm_add_row.addWidget(self.new_room_btn)
        rt_lay.addLayout(rm_add_row)
        r_scroll = QScrollArea()
        r_scroll.setWidgetResizable(True)
        r_host = QWidget()
        r_host.setObjectName("MembersScrollHost")
        self.rooms_layout = QVBoxLayout(r_host)
        self.rooms_layout.setSpacing(6)
        self.rooms_layout.addStretch(1)
        r_scroll.setWidget(r_host)
        rt_lay.addWidget(r_scroll, 1)
        self.tabs.addTab(rooms_tab, "Rooms")

        # Bans tab
        bans_tab = QWidget()
        bans_tab.setObjectName("TabPage")
        bt_lay = QVBoxLayout(bans_tab)
        bt_lay.setContentsMargins(0, 8, 0, 0)
        b_scroll = QScrollArea()
        b_scroll.setWidgetResizable(True)
        b_host = QWidget()
        b_host.setObjectName("BansScrollHost")
        self.bans_layout = QVBoxLayout(b_host)
        self.bans_layout.setSpacing(6)
        self.bans_layout.addStretch(1)
        b_scroll.setWidget(b_host)
        bt_lay.addWidget(b_scroll)
        self.tabs.addTab(bans_tab, "Bans")

        r_lay.addWidget(self.tabs, 1)
        ws_layout.addWidget(self.right_panel)

        self._apply_theme("light")
        self._render_idle_qr()
        if auto_start:
            QTimer.singleShot(100, self.start_server)

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------

    def _apply_theme(self, mode: str) -> None:
        self._mode = mode
        app = QApplication.instance()
        if app is not None:
            app.setPalette(build_palette(mode))  # type: ignore[attr-defined]
            app.setStyleSheet(build_qss(mode))  # type: ignore[attr-defined]
        p = PALETTES[mode]
        self.theme_btn.setIcon(svg_icon("sun" if mode == "dark" else "moon", p["text_primary"], 16))
        self._sync_status_colors()

    def _toggle_theme(self) -> None:
        self.setUpdatesEnabled(False)
        try:
            self._apply_theme("dark" if self._mode == "light" else "light")
            if self._running:
                self._refresh_runtime_state()
        finally:
            self.setUpdatesEnabled(True)

    def _sync_status_colors(self) -> None:
        p = PALETTES[self._mode]
        if self._running:
            self.status_dot_lbl.setText("● Online")
            self.status_dot_lbl.setStyleSheet(f"color: {p['online']};")
            self.header_pill.setText("● Online")
            self.header_pill.setStyleSheet(f"color: {p['online']};")
        else:
            self.status_dot_lbl.setText("● Stopped")
            self.status_dot_lbl.setStyleSheet(f"color: {p['text_secondary']};")
            self.header_pill.setText("● Offline")
            self.header_pill.setStyleSheet(f"color: {p['text_secondary']};")

    # ------------------------------------------------------------------
    # Server Lifecycle (TCP + Web Gateway + Public Tunnel)
    # ------------------------------------------------------------------

    def _toggle_server(self) -> None:
        if self._running:
            self.stop_server()
        else:
            self.start_server()

    def start_server(self) -> None:
        if self._running:
            return
        try:
            tcp_port = int(self.tcp_port_input.text().strip())
            web_port = int(self.web_port_input.text().strip())
            if not (1 <= tcp_port <= 65535 and 1 <= web_port <= 65535):
                raise ValueError
        except ValueError:
            QMessageBox.warning(self, "Invalid Port", "TCP and Web ports must be 1–65535.")
            return

        persist = self.persist_check.isChecked()
        use_public = self.public_check.isChecked()

        try:
            srv = TCPChatServer(
                host=DEFAULT_BIND_HOST,
                port=tcp_port,
                admin_password=self._admin_password,
                persist=persist,
                check_ip_bans=self._check_ip_bans,
                idle_timeout=self._idle_timeout,
                log_callback=lambda line: self._bridge.log_received.emit(line),
            )
            cleaned = srv.storage.cleanup_orphan_uploads(self._retention_days)
            if cleaned:
                self._append_log(f"Cleaned up {cleaned} orphaned/expired upload(s).")
            srv.start(blocking=False)
        except OSError as exc:
            QMessageBox.critical(self, "Server Error", f"Failed to start TCP server:\n{exc}")
            return

        self._tcp_server = srv
        lan_ips = get_lan_ipv4_addresses()
        lan_urls = [f"http://{ip}:{web_port}" for ip in lan_ips]
        self._lan_url = lan_urls[0] if lan_urls else (build_join_url(port=web_port) or "")
        self._public_url = ""

        app = create_gateway_app(
            tcp_host="127.0.0.1",
            tcp_port=tcp_port,
            storage=srv.storage,
            lan_urls=lan_urls,
        )
        self._gateway_app = app
        self._start_web_thread(app, DEFAULT_HTTP_HOST, web_port)

        self._running = True
        self.tcp_port_input.setEnabled(False)
        self.web_port_input.setEnabled(False)
        self.persist_check.setEnabled(False)
        self.public_check.setEnabled(False)
        self.start_stop_btn.setText("Stop Server")
        self.announce_btn.setEnabled(True)
        self._stat_labels["state"].setText("Online")
        self._stat_labels["ports"].setText(f"{tcp_port} / {web_port}")
        self._sync_status_colors()

        if self._lan_url:
            self.lan_url_lbl.setText(f"Same Wi-Fi: {self._lan_url}")
            self._set_qr_for_url(self._lan_url)
            self.copy_url_btn.setEnabled(True)
        else:
            self.lan_url_lbl.setText(NO_LAN_MESSAGE)

        if use_public:
            self.public_url_lbl.setText("Starting public tunnel for other networks…")
            proc, _ = start_public_tunnel(
                web_port,
                on_url=lambda u: self._bridge.tunnel_url_ready.emit(u),
                on_status=lambda s: self._bridge.tunnel_status_changed.emit(s),
            )
            self._tunnel_proc = proc
        else:
            self.public_url_lbl.setText("LAN-only mode (public tunnel disabled)")

        self._append_log(f"TCP Server listening on 0.0.0.0:{tcp_port}; Web Gateway on 0.0.0.0:{web_port}")
        self._refresh_runtime_state()
        self._refresh_timer.start()

    def _start_web_thread(self, app: web.Application, host: str, port: int) -> None:
        loop = asyncio.new_event_loop()
        self._web_loop = loop

        def _run() -> None:
            asyncio.set_event_loop(loop)
            runner = web.AppRunner(app, access_log=None)
            try:
                loop.run_until_complete(runner.setup())
                site = web.TCPSite(runner, host, port)
                loop.run_until_complete(site.start())
                loop.run_forever()
            except Exception as exc:
                self._bridge.startup_failed.emit(f"Web Gateway failed on port {port}: {exc}")
            finally:
                try:
                    loop.run_until_complete(runner.cleanup())
                except Exception:
                    pass
                loop.close()

        t = threading.Thread(target=_run, name="ServerUIWebGateway", daemon=True)
        self._web_thread = t
        t.start()

    def stop_server(self) -> None:
        self._refresh_timer.stop()
        if self._tunnel_proc is not None:
            stop_public_tunnel(self._tunnel_proc)
            self._tunnel_proc = None

        if self._web_loop is not None and self._web_loop.is_running():
            self._web_loop.call_soon_threadsafe(self._web_loop.stop)
        if self._web_thread is not None and self._web_thread.is_alive():
            self._web_thread.join(timeout=2.0)
        self._web_loop = None
        self._web_thread = None
        self._gateway_app = None

        if self._tcp_server is not None:
            self._tcp_server.stop()
            self._tcp_server = None

        self._running = False
        self._public_url = ""
        self.tcp_port_input.setEnabled(True)
        self.web_port_input.setEnabled(True)
        self.persist_check.setEnabled(True)
        self.public_check.setEnabled(True)
        self.start_stop_btn.setText("Start Server")
        self.announce_btn.setEnabled(False)
        self.copy_url_btn.setEnabled(False)
        self._stat_labels["state"].setText("Stopped")
        self._stat_labels["users"].setText("0")
        self._stat_labels["rooms"].setText("0")
        self._sync_status_colors()
        self._render_idle_qr()
        self._clear_layout(self.users_layout)
        self._clear_layout(self.rooms_layout)
        self._clear_layout(self.bans_layout)
        self._append_log("Server stopped.")

    # ------------------------------------------------------------------
    # Signal Handlers & Runtime Moderation
    # ------------------------------------------------------------------

    def _on_tunnel_url(self, url: str) -> None:
        self._public_url = url
        if self._gateway_app is not None:
            self._gateway_app[PUBLIC_URL_KEY] = url
        self.public_url_lbl.setText(f"Public (Any Network): {url}")
        self._set_qr_for_url(url)
        self.copy_url_btn.setEnabled(True)
        self._append_log(f"Public URL active: {url}")

    def _on_tunnel_status(self, msg: str) -> None:
        self._append_log(msg)
        if not self._public_url:
            self.public_url_lbl.setText(msg)

    def _on_startup_failed(self, msg: str) -> None:
        self._append_log(f"ERROR: {msg}")
        QMessageBox.warning(self, "Web Gateway Error", msg)

    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())
        if self._running and ("CONNECTED:" in line or "DISCONNECTED:" in line):
            self._refresh_runtime_state()

    def _set_qr_for_url(self, url: str) -> None:
        try:
            png = render_qr_png_bytes(url, scale=4, border=2)
            pm = QPixmap()
            if pm.loadFromData(png):
                self.qr_lbl.setPixmap(
                    pm.scaled(
                        156,
                        156,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
        except Exception:
            pass

    def _render_idle_qr(self) -> None:
        self.qr_lbl.clear()
        self.qr_lbl.setText("QR appears when server starts")
        self.public_url_lbl.setText("Start server to generate Public & LAN URLs")
        self.lan_url_lbl.setText("")

    def _toggle_pw_visibility(self) -> None:
        self._show_pw = not self._show_pw
        self.pw_display.setEchoMode(
            QLineEdit.EchoMode.Normal if self._show_pw else QLineEdit.EchoMode.Password
        )
        self.pw_eye_btn.setText("Hide" if self._show_pw else "Show")

    def _copy_text(self, text: str, status_msg: str) -> None:
        if not text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
            self._append_log(status_msg)

    def _send_announcement(self) -> None:
        if not self._tcp_server:
            return
        text = self.announce_input.text().strip()
        if not text:
            return
        self.announce_input.clear()
        self._tcp_server._broadcast_system(f"[ANNOUNCEMENT] {text}", level="admin")
        self._append_log(f"ANNOUNCEMENT: {text}")

    def _create_room(self) -> None:
        if not self._tcp_server:
            return
        name = self.new_room_input.text().strip()
        if not name:
            return
        self.new_room_input.clear()
        with self._tcp_server._lock:
            if not any(r.lower() == name.lower() for r in self._tcp_server.rooms):
                self._tcp_server.rooms.append(name)
                self._tcp_server.storage.ensure_room(name)
        self._tcp_server._broadcast_presence()
        self._refresh_runtime_state()

    def _kick_user(self, nick: str) -> None:
        if not self._tcp_server:
            return
        with self._tcp_server._lock:
            sess = self._tcp_server.clients.get(nick.lower())
        if sess is not None:
            sess.terminated_by_admin = True
            sess.send_sync("KICKED", {"reason": "Kicked from Server Dashboard"})
            sess.close()
            self._append_log(f"ADMIN KICK: {nick}")
            self._refresh_runtime_state()

    def _ban_user(self, nick: str) -> None:
        if not self._tcp_server:
            return
        with self._tcp_server._lock:
            sess = self._tcp_server.clients.get(nick.lower())
        ip = sess.addr[0] if (sess is not None and sess.addr) else ""
        self._tcp_server.ban_manager.ban(
            nickname=nick, ip=ip, reason="Banned from Server Dashboard", banned_by="ServerUI"
        )
        if sess is not None:
            sess.terminated_by_admin = True
            sess.send_sync("BANNED", {"reason": "Banned from Server Dashboard"})
            sess.close()
        self._append_log(f"ADMIN BAN: {nick}")
        self._refresh_runtime_state()

    def _unban_user(self, nick: str) -> None:
        if not self._tcp_server:
            return
        self._tcp_server.ban_manager.unban(nick)
        self._append_log(f"ADMIN UNBAN: {nick}")
        self._refresh_runtime_state()

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count() > 1:
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _refresh_runtime_state(self) -> None:
        if not self._tcp_server:
            return
        with self._tcp_server._lock:
            users = [
                {
                    "nickname": s.nickname,
                    "role": s.role,
                    "avatar_color": s.avatar_color,
                    "ip": s.addr[0] if s.addr else "",
                }
                for s in self._tcp_server.clients.values()
            ]
            rooms = list(self._tcp_server.rooms)
        bans = self._tcp_server.ban_manager.list_bans()

        self._stat_labels["users"].setText(str(len(users)))
        self._stat_labels["rooms"].setText(str(len(rooms)))
        p = PALETTES[self._mode]

        # Users
        self._clear_layout(self.users_layout)
        if not users:
            empty = QLabel("No users connected")
            empty.setObjectName("MutedLabel")
            empty.setFont(make_font(9))
            self.users_layout.insertWidget(0, empty)
        else:
            for u in users:
                nick = str(u["nickname"])
                card = QFrame()
                card.setObjectName("ProfileStrip")
                row = QHBoxLayout(card)
                row.setContentsMargins(10, 8, 10, 8)
                row.setSpacing(8)
                av = QLabel()
                av.setFixedSize(30, 30)
                av.setPixmap(
                    create_avatar_pixmap(
                        initials_for(nick),
                        str(u["avatar_color"]),
                        size=30,
                        online_dot=True,
                        ring_hex=p["bg_card"],
                    )
                )
                row.addWidget(av)
                col = QVBoxLayout()
                col.setSpacing(1)
                n_lbl = QLabel(nick)
                n_lbl.setFont(make_font(9, bold=True))
                ip_lbl = QLabel(f"{u['ip']} • {u['role']}")
                ip_lbl.setObjectName("MutedLabel")
                ip_lbl.setFont(make_font(8))
                col.addWidget(n_lbl)
                col.addWidget(ip_lbl)
                row.addLayout(col, 1)
                k_btn = QPushButton("Kick")
                k_btn.setObjectName("SecondaryPill")
                k_btn.setMinimumHeight(26)
                k_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
                k_btn.clicked.connect(lambda _=False, n=nick: self._kick_user(n))
                b_btn = QPushButton("Ban")
                b_btn.setObjectName("DangerPill")
                b_btn.setMinimumHeight(26)
                b_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
                b_btn.clicked.connect(lambda _=False, n=nick: self._ban_user(n))
                row.addWidget(k_btn)
                row.addWidget(b_btn)
                self.users_layout.insertWidget(self.users_layout.count() - 1, card)

        # Rooms
        self._clear_layout(self.rooms_layout)
        for r in rooms:
            card = QFrame()
            card.setObjectName("ProfileStrip")
            row = QHBoxLayout(card)
            row.setContentsMargins(10, 8, 10, 8)
            lbl = QLabel(f"# {r}")
            lbl.setFont(make_font(9, bold=True))
            row.addWidget(lbl, 1)
            self.rooms_layout.insertWidget(self.rooms_layout.count() - 1, card)

        # Bans
        self._clear_layout(self.bans_layout)
        if not bans:
            empty_b = QLabel("No banned users")
            empty_b.setObjectName("MutedLabel")
            empty_b.setFont(make_font(9))
            self.bans_layout.insertWidget(0, empty_b)
        else:
            for b in bans:
                bnick = str(b.get("nickname", ""))
                card = QFrame()
                card.setObjectName("ProfileStrip")
                row = QHBoxLayout(card)
                row.setContentsMargins(10, 8, 10, 8)
                lbl = QLabel(f"{bnick}\n{b.get('reason', '')}")
                lbl.setFont(make_font(9))
                row.addWidget(lbl, 1)
                ub_btn = QPushButton("Unban")
                ub_btn.setObjectName("PrimaryPill")
                ub_btn.setMinimumHeight(26)
                ub_btn.setStyleSheet("padding: 3px 9px; font-size: 11px;")
                ub_btn.clicked.connect(lambda _=False, n=bnick: self._unban_user(n))
                row.addWidget(ub_btn)
                self.bans_layout.insertWidget(self.bans_layout.count() - 1, card)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.stop_server()
        super().closeEvent(event)

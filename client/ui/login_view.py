"""Cosmos-inspired PySide6 login card and connection controller."""

from __future__ import annotations

import json
import re
import threading
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from client.tcp_client import TCPClient
from client.ui.icons import logo_pixmap
from client.ui.theme import PALETTES, create_avatar_pixmap, initials_for, make_font
from shared.config import AVATAR_COLORS, CLIENT_PREFS_FILE, DEFAULT_HOST, DEFAULT_PORT


class LoginView(QWidget):
    """Centered editorial login card for connecting to TCP Messenger."""

    authenticated = Signal(dict)
    _connect_finished = Signal(bool, object)

    def __init__(
        self,
        client: TCPClient,
        default_host: str = DEFAULT_HOST,
        default_port: int = DEFAULT_PORT,
    ) -> None:
        super().__init__()
        self.setObjectName("LoginView")
        self.client = client
        self.selected_color = AVATAR_COLORS[0]
        self._connecting = False
        self._mode = "light"

        self._connect_finished.connect(self._on_connect_finished)

        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setObjectName("LoginCard")
        card.setFixedWidth(420)
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(32, 30, 32, 28)
        layout.setSpacing(10)

        logo_lbl = QLabel()
        logo_lbl.setPixmap(logo_pixmap(56))
        logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(logo_lbl)

        title = QLabel("TCP Messenger")
        title.setFont(make_font(20, bold=True))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        sub = QLabel("Computer Network Lab  •  Raw TCP Socket Chat")
        sub.setObjectName("MutedLabel")
        sub.setFont(make_font(10))
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(sub)

        self.avatar_preview = QLabel()
        self.avatar_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.avatar_preview)

        swatch_row = QHBoxLayout()
        swatch_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        swatch_row.setSpacing(8)
        self._swatch_btns: list[tuple[str, QPushButton]] = []
        for color in AVATAR_COLORS:
            btn = QPushButton()
            btn.setFixedSize(22, 22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=color: self._select_color(c))
            swatch_row.addWidget(btn)
            self._swatch_btns.append((color, btn))
        layout.addLayout(swatch_row)

        prefs = self._load_prefs()
        saved_host = str(prefs.get("host") or default_host)
        saved_port = str(prefs.get("port") or default_port)
        saved_nick = str(prefs.get("nickname") or "")

        nick_lbl = QLabel("Nickname")
        nick_lbl.setObjectName("MutedLabel")
        nick_lbl.setFont(make_font(9, bold=True))
        layout.addWidget(nick_lbl)

        self.nick_entry = QLineEdit()
        self.nick_entry.setPlaceholderText("Enter your display name (e.g. Alice)")
        self.nick_entry.setMaxLength(24)
        if saved_nick:
            self.nick_entry.setText(saved_nick)
        self.nick_entry.textChanged.connect(self._refresh_avatar_preview)
        self.nick_entry.textChanged.connect(lambda: self._clear_field_error(self.nick_error))
        self.nick_entry.returnPressed.connect(self._attempt_connect)
        layout.addWidget(self.nick_entry)

        self.nick_error = QLabel("")
        self.nick_error.setObjectName("ErrorLabel")
        self.nick_error.setFont(make_font(8))
        self.nick_error.setVisible(False)
        layout.addWidget(self.nick_error)

        hp_row = QHBoxLayout()
        hp_row.setSpacing(10)

        host_col = QVBoxLayout()
        host_lbl = QLabel("Server IP / Host")
        host_lbl.setObjectName("MutedLabel")
        host_lbl.setFont(make_font(9, bold=True))
        self.host_entry = QLineEdit(saved_host)
        self.host_entry.textChanged.connect(lambda: self._clear_field_error(self.host_error))
        self.host_entry.returnPressed.connect(self._attempt_connect)
        host_col.addWidget(host_lbl)
        host_col.addWidget(self.host_entry)

        port_col = QVBoxLayout()
        port_lbl = QLabel("Port")
        port_lbl.setObjectName("MutedLabel")
        port_lbl.setFont(make_font(9, bold=True))
        self.port_entry = QLineEdit(saved_port)
        self.port_entry.setFixedWidth(100)
        self.port_entry.textChanged.connect(lambda: self._clear_field_error(self.host_error))
        self.port_entry.returnPressed.connect(self._attempt_connect)
        port_col.addWidget(port_lbl)
        port_col.addWidget(self.port_entry)

        hp_row.addLayout(host_col, 1)
        hp_row.addLayout(port_col)
        layout.addLayout(hp_row)

        self.host_error = QLabel("")
        self.host_error.setObjectName("ErrorLabel")
        self.host_error.setFont(make_font(8))
        self.host_error.setVisible(False)
        layout.addWidget(self.host_error)

        self.admin_check = QCheckBox("Login as Admin (Kick / Ban / Announce)")
        self.admin_check.toggled.connect(self._toggle_admin_fields)
        layout.addWidget(self.admin_check)

        self.password_entry = QLineEdit()
        self.password_entry.setPlaceholderText("Admin password (see data/.admin_password)")
        self.password_entry.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_entry.setVisible(False)
        self.password_entry.textChanged.connect(lambda: self._clear_field_error(self.pw_error))
        self.password_entry.returnPressed.connect(self._attempt_connect)
        layout.addWidget(self.password_entry)

        self.pw_error = QLabel("")
        self.pw_error.setObjectName("ErrorLabel")
        self.pw_error.setFont(make_font(8))
        self.pw_error.setVisible(False)
        layout.addWidget(self.pw_error)

        self.error_label = QLabel("")
        self.error_label.setObjectName("ErrorLabel")
        self.error_label.setFont(make_font(9))
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

        self.connect_btn = QPushButton("Connect to Chat")
        self.connect_btn.setObjectName("PrimaryPill")
        self.connect_btn.setFixedHeight(42)
        self.connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.connect_btn.clicked.connect(self._attempt_connect)
        layout.addWidget(self.connect_btn)

        self._spinner_step = 0
        self._spinner_timer = QTimer(self)
        self._spinner_timer.timeout.connect(self._tick_spinner)

        self._apply_swatch_styles()
        self._refresh_avatar_preview()
        self.nick_entry.setFocus()

    def set_theme_mode(self, mode: str) -> None:
        self._mode = mode
        self._spinner_step = 0
        self._spinner_timer = QTimer(self)
        self._spinner_timer.timeout.connect(self._tick_spinner)

        self._apply_swatch_styles()
        self._refresh_avatar_preview()
        self.nick_entry.setFocus()

    @staticmethod
    def _set_field_error(lbl: QLabel, message: str) -> None:
        lbl.setText(message)
        lbl.setVisible(bool(message))

    @staticmethod
    def _clear_field_error(lbl: QLabel) -> None:
        if lbl.isVisible():
            lbl.clear()
            lbl.setVisible(False)

    def _tick_spinner(self) -> None:
        dots = "." * ((self._spinner_step % 3) + 1)
        self._spinner_step += 1
        self.connect_btn.setText(f"Connecting{dots}")

    def set_error(self, message: str) -> None:
        self.error_label.setText(message)

    def _select_color(self, color: str) -> None:
        self.selected_color = color
        self._spinner_step = 0
        self._spinner_timer = QTimer(self)
        self._spinner_timer.timeout.connect(self._tick_spinner)

        self._apply_swatch_styles()
        self._refresh_avatar_preview()
        self.nick_entry.setFocus()

    def _apply_swatch_styles(self) -> None:
        ring = PALETTES[self._mode]["text_primary"]
        for c, btn in self._swatch_btns:
            border = f"2px solid {ring}" if c == self.selected_color else "none"
            btn.setStyleSheet(
                f"background-color: {c}; border-radius: 11px; border: {border};"
            )

    def _refresh_avatar_preview(self) -> None:
        nick = self.nick_entry.text().strip() or "ME"
        ring = PALETTES[self._mode]["bg_surface"]
        self.avatar_preview.setPixmap(
            create_avatar_pixmap(
                initials_for(nick), self.selected_color, size=56, online_dot=True, ring_hex=ring
            )
        )

    def _toggle_admin_fields(self, checked: bool) -> None:
        self.password_entry.setVisible(checked)
        if checked:
            self.password_entry.setFocus()

    def _attempt_connect(self) -> None:
        if self._connecting:
            return
        nick = self.nick_entry.text().strip()
        host = self.host_entry.text().strip() or DEFAULT_HOST
        port_raw = self.port_entry.text().strip() or str(DEFAULT_PORT)
        is_admin = self.admin_check.isChecked()
        password = self.password_entry.text() if is_admin else ""

        self._clear_field_error(self.nick_error)
        self._clear_field_error(self.host_error)
        self._clear_field_error(self.pw_error)
        self.set_error("")

        if not nick:
            self._set_field_error(self.nick_error, "Please enter a nickname.")
            self.nick_entry.setFocus()
            return
        if not re.match(r"^[A-Za-z0-9 _-]+$", nick):
            self._set_field_error(
                self.nick_error, "Use letters, numbers, spaces, _ or - only."
            )
            self.nick_entry.setFocus()
            return
        if not host:
            self._set_field_error(self.host_error, "Server IP / Host is required.")
            self.host_entry.setFocus()
            return
        try:
            port = int(port_raw)
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            self._set_field_error(self.host_error, "Port must be between 1 and 65535.")
            self.port_entry.setFocus()
            return
        if is_admin and not password:
            self._set_field_error(self.pw_error, "Please enter the admin password.")
            self.password_entry.setFocus()
            return

        self._connecting = True
        self._last_target = (host, port)
        self._spinner_step = 0
        self.connect_btn.setEnabled(False)
        self.connect_btn.setText("Connecting…")
        self._spinner_timer.start(300)

        def worker() -> None:
            prefs = self._load_prefs()
            tokens = prefs.get("tokens", {}) if isinstance(prefs.get("tokens"), dict) else {}
            resume_token = tokens.get(nick.lower()) if not is_admin else None
            ok, result = self.client.connect(
                host=host,
                port=port,
                nickname=nick,
                avatar_color=self.selected_color,
                is_admin=is_admin,
                password=password,
                resume_token=resume_token if isinstance(resume_token, str) else None,
            )
            self._connect_finished.emit(ok, result)

        threading.Thread(target=worker, daemon=True).start()

    def _on_connect_finished(self, ok: bool, result: Any) -> None:
        self._connecting = False
        self._spinner_timer.stop()
        self.connect_btn.setEnabled(True)
        self.connect_btn.setText("Connect to Chat")
        if ok and isinstance(result, dict):
            self._save_prefs(
                self.host_entry.text().strip() or DEFAULT_HOST,
                self.port_entry.text().strip() or str(DEFAULT_PORT),
                self.nick_entry.text().strip(),
                result.get("resume_token"),
            )
            self.authenticated.emit(result)
        else:
            raw_err = str(result)
            if raw_err.startswith("Connection failed:"):
                host, port = getattr(self, "_last_target", (DEFAULT_HOST, DEFAULT_PORT))
                self.set_error(f"Can't reach the server at {host}:{port}. Is it running?")
            else:
                self.set_error(raw_err)

    @staticmethod
    def _load_prefs() -> dict[str, Any]:
        try:
            if CLIENT_PREFS_FILE.is_file():
                data = json.loads(CLIENT_PREFS_FILE.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    @staticmethod
    def _save_prefs(
        host: str, port: str, nickname: str, resume_token: str | None = None
    ) -> None:
        try:
            prefs = LoginView._load_prefs()
            tokens = prefs.get("tokens") if isinstance(prefs.get("tokens"), dict) else {}
            if resume_token and nickname:
                tokens[nickname.strip().lower()] = resume_token
            CLIENT_PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
            CLIENT_PREFS_FILE.write_text(
                json.dumps(
                    {
                        "host": host,
                        "port": port,
                        "nickname": nickname,
                        "tokens": tokens,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

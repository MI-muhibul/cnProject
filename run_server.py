"""Entry point for running the TCP Messenger server."""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import sys
from pathlib import Path

from server.tcp_server import TCPChatServer
from shared.config import (
    ADMIN_SECRET_FILE,
    DEFAULT_BIND_HOST,
    DEFAULT_HTTP_PORT,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PORT,
    ENV_ADMIN_PASSWORD,
)
from shared.qr_utils import build_join_url, format_join_box


def resolve_admin_password(cli_password: str | None) -> tuple[str, str]:
    """Resolve admin password from CLI, env, or generate a secret file."""
    if cli_password:
        return cli_password, "CLI flag"
    if ENV_ADMIN_PASSWORD:
        return ENV_ADMIN_PASSWORD, "TCPCHAT_ADMIN_PASSWORD env"

    ADMIN_SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_urlsafe(12)
    ADMIN_SECRET_FILE.write_text(generated + "\n", encoding="utf-8")
    try:
        os.chmod(ADMIN_SECRET_FILE, 0o600)
    except OSError:
        pass
    return generated, f"generated -> {ADMIN_SECRET_FILE}"


def configure_logging(log_file: str | None = None) -> logging.Logger:
    """Configure structured logging to stdout and optional log file."""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )
    return logging.getLogger("tcp_messenger.server")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the TCP Messenger multi-client socket server."
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_BIND_HOST,
        help=f"IP/interface to bind (default: {DEFAULT_BIND_HOST})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"TCP port to listen on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--admin-password",
        default=None,
        help="Administrator password (or set TCPCHAT_ADMIN_PASSWORD env)",
    )
    parser.add_argument(
        "--no-persist",
        action="store_true",
        help="Disable SQLite/disk persistence (in-memory mode)",
    )
    parser.add_argument(
        "--ban-ip",
        action="store_true",
        help="Also enforce IP bans in addition to nickname bans (caution on shared NAT/Wi-Fi)",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=DEFAULT_IDLE_TIMEOUT,
        help=f"Seconds of inactivity before dropping silent sockets (default: {DEFAULT_IDLE_TIMEOUT})",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional path to write structured server logs",
    )
    parser.add_argument(
        "--http-port",
        type=int,
        default=DEFAULT_HTTP_PORT,
        help=f"Web Gateway HTTP port for Server UI (default: {DEFAULT_HTTP_PORT})",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=None,
        help="Optional days to retain uploaded attachments before cleanup",
    )
    parser.add_argument(
        "--headless",
        "--no-gui",
        action="store_true",
        help="Run in terminal/headless mode instead of launching the PySide6 Server UI",
    )
    parser.add_argument(
        "--auto-start",
        action="store_true",
        help="Automatically start the server when launching the Server UI",
    )
    return parser.parse_args()


def _launch_gui(args: argparse.Namespace) -> int:
    from PySide6.QtWidgets import QApplication
    from server.ui.server_window import ServerDashboard

    admin_password, _ = resolve_admin_password(args.admin_password)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = ServerDashboard(
        default_tcp_port=args.port,
        default_http_port=args.http_port,
        admin_password=admin_password,
        default_persist=not args.no_persist,
        check_ip_bans=args.ban_ip,
        idle_timeout=args.idle_timeout,
        retention_days=args.retention_days,
        auto_start=args.auto_start,
    )
    win.show()
    return app.exec()


def main() -> None:
    args = parse_args()
    if not args.headless:
        try:
            sys.exit(_launch_gui(args))
        except ImportError as exc:
            print(f"PySide6 unavailable ({exc}); falling back to headless server mode.")
    logger = configure_logging(args.log_file)
    admin_password, pw_source = resolve_admin_password(args.admin_password)

    server = TCPChatServer(
        host=args.host,
        port=args.port,
        admin_password=admin_password,
        persist=not args.no_persist,
        check_ip_bans=args.ban_ip,
        idle_timeout=args.idle_timeout,
        logger=logger,
    )
    cleaned = server.storage.cleanup_orphan_uploads(args.retention_days)
    if cleaned:
        logger.info("Cleaned up %d orphaned/expired upload(s)", cleaned)

    print("=" * 66)
    print("  TCP Messenger Server - Computer Network Lab Project")
    print("=" * 66)
    print(f"  Bind Address   : {args.host}:{args.port}")
    print(f"  Admin Password : ******** ({pw_source})")
    print(f"  Persistence    : {'Disabled (--no-persist)' if args.no_persist else 'SQLite + Disk'}")
    print(f"  Wireshark Tip  : tcp.port == {args.port}")
    print("  Press Ctrl+C to shut down cleanly.")
    print("=" * 66)
    join_url = build_join_url(host=args.host, port=DEFAULT_HTTP_PORT)
    print(format_join_box(join_url, title="Join via Web Gateway (Phone / Browser)"))

    try:
        server.start(blocking=True)
    except KeyboardInterrupt:
        print("\nShutting down server...")
        server.stop()
        sys.exit(0)


if __name__ == "__main__":
    main()

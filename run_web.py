"""Entry point for running the TCP Messenger Web Gateway (with optional embedded TCP server)."""

from __future__ import annotations

import argparse
import logging
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from aiohttp import web

from run_server import configure_logging, resolve_admin_password
from server.tcp_server import TCPChatServer
from shared.config import (
    DEFAULT_BIND_HOST,
    DEFAULT_HOST,
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_PORT,
)
from shared.qr_utils import format_join_box, get_lan_ipv4_addresses
from web.gateway import PUBLIC_URL_KEY, create_gateway_app


def print_qr_code(url: str | None, title: str = "Scan to Join TCP Messenger") -> None:
    """Print a clear terminal box with the join URL and scannable QR code."""
    print(format_join_box(url, title=title), flush=True)


TUNNEL_URL_RE = re.compile(
    r"https://[a-zA-Z0-9-]+\.(?:trycloudflare\.com|lhr\.life)"
)


def extract_tunnel_url(line: str) -> str | None:
    """Extract a Cloudflare Quick Tunnel or localhost.run HTTPS URL from a log line."""
    match = TUNNEL_URL_RE.search(line)
    return match.group(0) if match else None


def find_cloudflared() -> str | None:
    """Locate cloudflared executable on PATH or standard Windows install paths."""
    found = shutil.which("cloudflared")
    if found:
        return found
    for candidate in (
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def start_public_tunnel(
    port: int,
    on_url: Any = None,
    on_status: Any = None,
) -> tuple[subprocess.Popen[str] | None, threading.Thread | None]:
    """Start a public HTTPS tunnel (cloudflared or built-in SSH localhost.run fallback)."""
    exe = find_cloudflared()
    if exe:
        cmd = [exe, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"]
        provider = "Cloudflare Quick Tunnel"
    else:
        ssh_exe = shutil.which("ssh")
        if not ssh_exe:
            msg = "Neither cloudflared nor ssh was found for public tunneling."
            if on_status is not None:
                on_status(msg)
            print(f"  [!] {msg}")
            return None, None
        cmd = [
            ssh_exe,
            "-o", "StrictHostKeyChecking=no",
            "-o", "ServerAliveInterval=30",
            "-R", f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
        ]
        provider = "SSH Tunnel (localhost.run)"

    if on_status is not None:
        on_status(f"Starting {provider}...")

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    def _watch_tunnel() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            url = extract_tunnel_url(line)
            if url:
                if on_url is not None:
                    on_url(url)
                if on_status is not None:
                    on_status(f"Public URL ready ({provider}): {url}")
                print("\n" + "=" * 68, flush=True)
                print(f"  PUBLIC INTERNET URL (Any Wi-Fi / 4G / 5G): {url}", flush=True)
                print("  Anyone with this link can join until you press Ctrl+C.", flush=True)
                print_qr_code(url, title="Public Internet Join URL")
                print("=" * 68 + "\n", flush=True)
                break

    watcher = threading.Thread(target=_watch_tunnel, name="PublicTunnelWatcher", daemon=True)
    watcher.start()
    return proc, watcher


def stop_public_tunnel(proc: subprocess.Popen[str] | None) -> None:
    """Terminate an active public tunnel subprocess cleanly."""
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the TCP Messenger Web Gateway (aiohttp WebSocket <-> raw TCP)."
    )
    parser.add_argument(
        "--http-host",
        default=DEFAULT_HTTP_HOST,
        help=f"HTTP/WebSocket bind host (default: {DEFAULT_HTTP_HOST})",
    )
    parser.add_argument(
        "--http-port",
        type=int,
        default=DEFAULT_HTTP_PORT,
        help=f"HTTP/WebSocket port (default: {DEFAULT_HTTP_PORT})",
    )
    parser.add_argument(
        "--tcp-host",
        default=DEFAULT_HOST,
        help=f"Upstream raw TCP server host (default: {DEFAULT_HOST})",
    )
    parser.add_argument(
        "--tcp-port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Upstream raw TCP server port (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--with-server",
        action="store_true",
        help="Start the raw TCPChatServer in the same process for easy demos",
    )
    parser.add_argument(
        "--admin-password",
        default=None,
        help="Admin password when --with-server is enabled",
    )
    parser.add_argument(
        "--no-persist",
        action="store_true",
        help="Disable SQLite/disk persistence when --with-server is enabled",
    )
    parser.add_argument(
        "--ban-ip",
        action="store_true",
        help="Enable IP-level ban checks when --with-server is enabled",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=DEFAULT_IDLE_TIMEOUT,
        help=f"Idle timeout in seconds when --with-server is enabled (default: {DEFAULT_IDLE_TIMEOUT})",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional log file path",
    )
    parser.add_argument(
        "--public",
        action="store_true",
        help="Expose web gateway over the internet via a free Cloudflare Quick Tunnel",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logger = configure_logging(args.log_file)

    tcp_server: TCPChatServer | None = None
    storage = None
    pw_note = ""

    if args.with_server:
        admin_password, pw_source = resolve_admin_password(args.admin_password)
        pw_note = f"******** ({pw_source})"
        tcp_server = TCPChatServer(
            host=DEFAULT_BIND_HOST,
            port=args.tcp_port,
            admin_password=admin_password,
            persist=not args.no_persist,
            check_ip_bans=args.ban_ip,
            idle_timeout=args.idle_timeout,
            logger=logger,
        )
        tcp_server.start(blocking=False)
        storage = tcp_server.storage

    lan_ips = get_lan_ipv4_addresses()
    urls = [f"http://{ip}:{args.http_port}" for ip in lan_ips]

    app = create_gateway_app(
        tcp_host=args.tcp_host,
        tcp_port=args.tcp_port,
        storage=storage,
        lan_urls=urls,
    )

    print("=" * 68)
    print("  TCP Messenger Web Gateway - Multi-Device Browser Access")
    print("=" * 68)
    print(f"  Local URL      : http://127.0.0.1:{args.http_port}")
    for u in urls:
        print(f"  LAN / Phone URL: {u}")
    print(f"  Upstream TCP   : {args.tcp_host}:{args.tcp_port}")
    if args.with_server:
        print(f"  Embedded Server: Running on 0.0.0.0:{args.tcp_port}")
        print(f"  Admin Password : {pw_note}")
    print(f"  Wireshark Tip  : tcp.port == {args.tcp_port}")
    print("-" * 68)
    print("  Wi-Fi & Firewall Note:")
    print("  • All phones/laptops must be on the SAME Wi-Fi network.")
    print(f"  • Windows Firewall: allow inbound TCP port {args.http_port} (and {args.tcp_port} for desktop clients).")
    print(f"  • Linux ufw       : sudo ufw allow {args.http_port}/tcp")
    print_qr_code(urls[0] if urls else None, title="Scan to Join TCP Messenger")
    if args.public:
        print("  Public Tunnel  : Starting Cloudflare Quick Tunnel...")
    print("=" * 68)

    tunnel_proc: subprocess.Popen[str] | None = None
    if args.public:
        tunnel_proc, _ = start_public_tunnel(
            args.http_port,
            on_url=lambda u: app.__setitem__(PUBLIC_URL_KEY, u),
        )

    try:
        web.run_app(
            app,
            host=args.http_host,
            port=args.http_port,
            print=lambda _msg: None,
        )
    except KeyboardInterrupt:
        pass
    finally:
        if tunnel_proc is not None and tunnel_proc.poll() is None:
            tunnel_proc.terminate()
            try:
                tunnel_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                tunnel_proc.kill()
        if tcp_server is not None:
            tcp_server.stop()
        sys.exit(0)


if __name__ == "__main__":
    main()

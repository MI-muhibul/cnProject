"""Shared LAN IPv4 discovery and QR code rendering helpers (backed by segno)."""

from __future__ import annotations

import io
import socket
import sys

import segno

from shared.config import DEFAULT_HTTP_PORT

NO_LAN_MESSAGE = (
    "No LAN IPv4 address detected. Connect to a Wi-Fi or LAN network "
    "to generate a scannable QR code."
)
_LOOPBACK_HOSTS = {"", "0.0.0.0", "127.0.0.1", "localhost", "::1"}


def _is_usable_lan_ipv4(ip: str) -> bool:
    return bool(
        ip
        and not ip.startswith("127.")
        and not ip.startswith("169.254.")
        and ip != "0.0.0.0"
    )


def get_lan_ipv4_addresses() -> list[str]:
    """Discover real non-loopback, non-link-local local IPv4 addresses."""
    found: list[str] = []
    # Primary outbound interface IP via UDP connect trick (no packets sent)
    for target in (("8.8.8.8", 80), ("192.0.2.1", 80)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(target)
                ip = s.getsockname()[0]
                if _is_usable_lan_ipv4(ip) and ip not in found:
                    found.append(ip)
                    break
        except OSError:
            continue

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if _is_usable_lan_ipv4(ip) and ip not in found:
                found.append(ip)
    except OSError:
        pass

    return found


def get_primary_lan_ip() -> str | None:
    """Return the preferred LAN IPv4 address, or None if unavailable."""
    ips = get_lan_ipv4_addresses()
    return ips[0] if ips else None


def build_join_url(
    host: str | None = None,
    port: int = DEFAULT_HTTP_PORT,
    scheme: str = "http",
) -> str | None:
    """Build a phone-accessible join URL using a real LAN IPv4 address."""
    candidate = (host or "").strip()
    if candidate.lower() in _LOOPBACK_HOSTS:
        resolved = get_primary_lan_ip()
    else:
        resolved = candidate
    if not resolved or not _is_usable_lan_ipv4(resolved):
        return None
    return f"{scheme}://{resolved}:{int(port)}"


def render_qr_svg(data: str, scale: int = 5, border: int = 2) -> str:
    """Render a deterministic SVG QR code string for `data`."""
    qr = segno.make(data, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=scale, border=border, xmldecl=False)
    return buf.getvalue().decode("utf-8")


def render_qr_png_bytes(data: str, scale: int = 5, border: int = 2) -> bytes:
    """Render a PNG QR code byte string for Qt QPixmap loading."""
    qr = segno.make(data, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=scale, border=border)
    return buf.getvalue()


def _stdout_supports_unicode_blocks() -> bool:
    enc = (getattr(sys.stdout, "encoding", None) or "").lower()
    if not enc:
        return False
    try:
        "\u2580\u2584\u2588".encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def render_qr_terminal(data: str) -> str:
    """Render a scannable terminal QR code, falling back to ASCII when needed."""
    qr = segno.make(data, error="m")
    if _stdout_supports_unicode_blocks():
        buf = io.StringIO()
        qr.terminal(out=buf, border=1, compact=True)
        return buf.getvalue().rstrip("\n")

    border = 1
    rows = qr.matrix
    width = len(rows[0]) + border * 2 if rows else 0
    lines: list[str] = []
    blank = "  " * width
    for _ in range(border):
        lines.append(blank)
    for row in rows:
        inner = "".join("##" if cell else "  " for cell in row)
        lines.append(("  " * border) + inner + ("  " * border))
    for _ in range(border):
        lines.append(blank)
    return "\n".join(lines)


def format_join_box(url: str | None, title: str = "Scan to Join TCP Messenger") -> str:
    """Format a clear terminal box with the join URL and scannable QR code."""
    if url:
        qr_lines = render_qr_terminal(url).splitlines()
        body_lines = [title, f"URL: {url}", ""] + qr_lines
    else:
        body_lines = [title, "", NO_LAN_MESSAGE]

    inner_width = max(len(line) for line in body_lines) + 4
    border = "+" + ("-" * inner_width) + "+"
    out = [border]
    for line in body_lines:
        out.append(f"|  {line.ljust(inner_width - 4)}  |")
    out.append(border)
    return "\n".join(out)

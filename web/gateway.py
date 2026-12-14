"""aiohttp Web Gateway bridging browser WebSockets 1:1 to raw TCPClient sockets."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from client.tcp_client import TCPClient
from server.storage import FILE_ID_PATTERN
from shared.config import (
    DEFAULT_HOST,
    DEFAULT_HTTP_PORT,
    DEFAULT_PORT,
    INLINE_IMAGE_MIMES,
    UPLOADS_DIR,
)
from shared.protocol import MsgType
from shared.qr_utils import NO_LAN_MESSAGE, build_join_url, render_qr_svg

STATIC_DIR = Path(__file__).resolve().parent / "static"
LOGGER = logging.getLogger("tcp_messenger.gateway")

TCP_HOST_KEY = web.AppKey("tcp_host", str)
TCP_PORT_KEY = web.AppKey("tcp_port", int)
UPLOADS_DIR_KEY = web.AppKey("uploads_dir", Path)
STORAGE_KEY = web.AppKey("storage", Any)
ACTIVE_WS_KEY = web.AppKey("active_websockets", set)
LAN_URLS_KEY = web.AppKey("lan_urls", list)
PUBLIC_URL_KEY = web.AppKey("public_url", str)


def create_gateway_app(
    tcp_host: str = DEFAULT_HOST,
    tcp_port: int = DEFAULT_PORT,
    uploads_dir: Path | str = UPLOADS_DIR,
    storage: Any = None,
    lan_urls: list[str] | None = None,
) -> web.Application:
    """Create the aiohttp web application serving the SPA and /ws TCP bridge."""
    app = web.Application()
    app[TCP_HOST_KEY] = tcp_host
    app[TCP_PORT_KEY] = int(tcp_port)
    app[UPLOADS_DIR_KEY] = Path(uploads_dir)
    app[STORAGE_KEY] = storage
    app[ACTIVE_WS_KEY] = set()
    app[LAN_URLS_KEY] = list(lan_urls) if lan_urls else []
    app[PUBLIC_URL_KEY] = ""

    app.router.add_get("/", _handle_index)
    app.router.add_get("/api/health", _handle_health)
    app.router.add_get("/api/info", _handle_info)
    app.router.add_get("/api/files/{file_id}", _handle_file_download)
    app.router.add_get("/ws", _handle_ws)
    if STATIC_DIR.is_dir():
        app.router.add_static("/static", STATIC_DIR, name="static")

    app.on_shutdown.append(_on_shutdown)
    return app


async def _on_shutdown(app: web.Application) -> None:
    for ws in list(app[ACTIVE_WS_KEY]):
        await ws.close(code=1001, message=b"Server shutdown")


async def _handle_index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC_DIR / "index.html")


async def _handle_health(request: web.Request) -> web.Response:
    return web.json_response(
        {
            "status": "ok",
            "tcp_target": f"{request.app[TCP_HOST_KEY]}:{request.app[TCP_PORT_KEY]}",
        }
    )


def _render_qr_svg(url: str) -> str:
    return render_qr_svg(url)


async def _handle_info(request: web.Request) -> web.Response:
    lan_urls = list(request.app[LAN_URLS_KEY])
    public_url = str(request.app[PUBLIC_URL_KEY] or "")
    if not public_url and not lan_urls:
        fallback = build_join_url(port=request.url.port or DEFAULT_HTTP_PORT)
        if fallback:
            lan_urls = [fallback]
    primary = public_url or (lan_urls[0] if lan_urls else None)
    return web.json_response(
        {
            "lan_urls": lan_urls,
            "public_url": public_url or None,
            "share_url": primary,
            "qr_svg": _render_qr_svg(primary) if primary else None,
            "no_lan_message": None if primary else NO_LAN_MESSAGE,
        }
    )


async def _handle_file_download(request: web.Request) -> web.StreamResponse:
    file_id = request.match_info.get("file_id", "")
    if not FILE_ID_PATTERN.match(file_id):
        raise web.HTTPBadRequest(text="Invalid file_id")

    storage = request.app.get(STORAGE_KEY)
    disk_path: Path | None = None
    raw_bytes: bytes | None = None
    filename = f"{file_id}.bin"
    mime_type = "application/octet-stream"

    if storage is not None:
        disk_path = storage.get_upload_path(file_id)
        if disk_path is None:
            raw_bytes = storage.read_upload(file_id)
        meta = storage.get_file_record(file_id)
        if meta:
            filename = str(meta.get("filename") or filename)
            mime_type = str(meta.get("mime_type") or mime_type)
    else:
        path = Path(request.app[UPLOADS_DIR_KEY]) / file_id
        if path.is_file():
            disk_path = path

    if disk_path is None and raw_bytes is None:
        raise web.HTTPNotFound(text="File not found")

    if request.query.get("name"):
        filename = Path(request.query["name"]).name or filename
    guessed, _ = mimetypes.guess_type(filename)
    if mime_type == "application/octet-stream" and guessed:
        mime_type = guessed

    safe_name = filename.replace('"', "")
    disposition = "inline" if mime_type in INLINE_IMAGE_MIMES else "attachment"
    headers = {
        "Content-Type": mime_type,
        "Content-Disposition": f'{disposition}; filename="{safe_name}"',
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
    }
    if disk_path is not None:
        return web.FileResponse(path=disk_path, headers=headers)
    return web.Response(
        body=raw_bytes,
        content_type=mime_type,
        headers=headers,
    )


def _allowed_ws_hosts(request: web.Request) -> set[str]:
    hosts: set[str] = set()
    for raw in (
        request.host,
        request.headers.get("X-Forwarded-Host", "").split(",")[0].strip(),
        urlparse(str(request.app.get(PUBLIC_URL_KEY) or "")).netloc,
    ):
        val = raw.strip().lower()
        if not val:
            continue
        hosts.add(val)
        if val.endswith(":80") or val.endswith(":443"):
            hosts.add(val.rsplit(":", 1)[0])
    return hosts


def _resolve_client_ip(request: web.Request) -> str:
    remote = request.remote or ""
    if remote in ("127.0.0.1", "::1"):
        cf_ip = request.headers.get("CF-Connecting-IP", "").strip()
        if cf_ip:
            return cf_ip
        xff = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if xff:
            return xff
    return remote


async def _handle_ws(request: web.Request) -> web.WebSocketResponse:
    origin = request.headers.get("Origin")
    if origin:
        parsed = urlparse(origin)
        origin_host = parsed.netloc.lower()
        if origin_host not in _allowed_ws_hosts(request):
            raise web.HTTPForbidden(text="Cross-origin WebSocket rejected")

    ws = web.WebSocketResponse(max_msg_size=10 * 1024 * 1024, heartbeat=25.0)
    await ws.prepare(request)
    request.app[ACTIVE_WS_KEY].add(ws)

    loop = asyncio.get_running_loop()
    send_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=256)
    outbound_queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue(
        maxsize=128
    )

    def on_tcp_event(ev_type: str, payload: dict[str, Any]) -> None:
        def _enqueue() -> None:
            try:
                send_queue.put_nowait({"type": ev_type, "payload": payload})
            except asyncio.QueueFull:
                asyncio.create_task(ws.close(code=1008, message=b"Slow consumer"))

        loop.call_soon_threadsafe(_enqueue)

    tcp_client = TCPClient(on_event=on_tcp_event)

    async def ws_writer() -> None:
        try:
            while True:
                item = await send_queue.get()
                if item is None or ws.closed:
                    break
                await ws.send_json(item)
        except Exception:
            pass

    async def tcp_sender() -> None:
        try:
            while True:
                item = await outbound_queue.get()
                if item is None:
                    break
                mtype, payload = item
                if not tcp_client.connected:
                    await send_queue.put(
                        {
                            "type": MsgType.ERROR,
                            "payload": {"message": "Not connected to TCP server."},
                        }
                    )
                    continue
                sent = await loop.run_in_executor(
                    None, tcp_client.send, mtype, payload
                )
                if not sent:
                    await send_queue.put(
                        {
                            "type": MsgType.ERROR,
                            "payload": {"message": "Failed to send TCP frame."},
                        }
                    )
        except Exception:
            pass

    writer_task = asyncio.create_task(ws_writer())
    sender_task = asyncio.create_task(tcp_sender())

    async def gateway_keepalive() -> None:
        try:
            while not ws.closed:
                await asyncio.sleep(10.0)
                if tcp_client.connected:
                    await loop.run_in_executor(None, tcp_client.send_ping)
        except asyncio.CancelledError:
            pass

    keepalive_task = asyncio.create_task(gateway_keepalive())

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    await ws.send_json(
                        {"type": MsgType.ERROR, "payload": {"message": "Malformed JSON"}}
                    )
                    continue

                if not isinstance(data, dict):
                    continue
                mtype = data.get("type")
                payload = data.get("payload")
                if not isinstance(payload, dict):
                    payload = {}

                if mtype == MsgType.AUTH:
                    since_raw = payload.get("since")
                    since_val = int(since_raw) if isinstance(since_raw, (int, float)) else None
                    rtok = payload.get("resume_token")
                    ok, result = await loop.run_in_executor(
                        None,
                        lambda: tcp_client.connect(
                            host=request.app[TCP_HOST_KEY],
                            port=request.app[TCP_PORT_KEY],
                            nickname=str(payload.get("nickname", "")),
                            avatar_color=str(payload.get("avatar_color", "#0084FF")),
                            is_admin=bool(payload.get("is_admin", False)),
                            password=str(payload.get("password", "")),
                            since=since_val,
                            resume_token=rtok if isinstance(rtok, str) else None,
                            client_ip=_resolve_client_ip(request),
                        ),
                    )
                    if ok and isinstance(result, dict):
                        await ws.send_json({"type": MsgType.AUTH_OK, "payload": result})
                        await ws.send_json(
                            {"type": "STATS", "payload": tcp_client.get_stats()}
                        )
                    else:
                        await ws.send_json(
                            {
                                "type": MsgType.AUTH_ERROR,
                                "payload": {
                                    "code": tcp_client.last_auth_error_code,
                                    "message": str(result),
                                },
                            }
                        )
                elif mtype == MsgType.PING:
                    # Always stamp PING with the gateway's perf_counter clock; never mix browser clocks
                    if tcp_client.connected:
                        await loop.run_in_executor(None, tcp_client.send_ping)
                elif mtype == "GET_STATS":
                    await ws.send_json(
                        {"type": "STATS", "payload": tcp_client.get_stats()}
                    )
                elif mtype == MsgType.FILE_CHUNK:
                    await outbound_queue.put((mtype, payload))
                elif isinstance(mtype, str):
                    try:
                        outbound_queue.put_nowait((mtype, payload))
                    except asyncio.QueueFull:
                        await ws.close(code=1008, message=b"Outbound queue full")
                        break
            elif msg.type == WSMsgType.ERROR:
                LOGGER.warning("WebSocket error: %s", ws.exception())
                break
    finally:
        tcp_client.disconnect(silent=True)
        try:
            outbound_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        try:
            send_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        writer_task.cancel()
        sender_task.cancel()
        keepalive_task.cancel()
        request.app[ACTIVE_WS_KEY].discard(ws)

    return ws

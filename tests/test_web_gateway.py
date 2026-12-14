"""Integration tests for the aiohttp Web Gateway bridging WebSockets to raw TCP."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from client.tcp_client import TCPClient
from run_web import extract_tunnel_url
from server.tcp_server import TCPChatServer
from shared.protocol import MsgType
from web.gateway import create_gateway_app


class TestWebGateway(unittest.IsolatedAsyncioTestCase):
    """Verify WebSocket <-> raw TCP bridging, file downloads, and reconnect catch-up."""

    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tcp_server = TCPChatServer(
            host="127.0.0.1",
            port=0,
            admin_password="secret",
            bans_file=Path(self.tmpdir.name) / "bans.json",
            db_file=Path(self.tmpdir.name) / "chat.db",
            uploads_dir=Path(self.tmpdir.name) / "uploads",
            log_callback=lambda _: None,
        )
        self.tcp_server.start(blocking=False)

        self.app = create_gateway_app(
            tcp_host="127.0.0.1",
            tcp_port=self.tcp_server.port,
            uploads_dir=self.tcp_server.storage.uploads_dir,
            storage=self.tcp_server.storage,
        )
        self.http_server = TestServer(self.app)
        self.http_client = TestClient(self.http_server)
        await self.http_client.start_server()

    async def asyncTearDown(self) -> None:
        await self.http_client.close()
        self.tcp_server.stop()
        self.tmpdir.cleanup()

    @staticmethod
    async def _recv_until(ws: Any, expected_type: str, predicate: Any = None) -> dict[str, Any]:
        deadline = time.monotonic() + 3.0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for WS frame {expected_type}")
            msg = await asyncio.wait_for(ws.receive_json(), timeout=remaining)
            if msg.get("type") == expected_type:
                payload = msg.get("payload", {})
                if predicate is None or predicate(payload):
                    return payload

    async def test_health_and_two_ws_plus_raw_tcp_realtime(self) -> None:
        resp = await self.http_client.get("/api/health")
        self.assertEqual(resp.status, 200)
        health = await resp.json()
        self.assertEqual(health["status"], "ok")

        info_resp = await self.http_client.get("/api/info")
        self.assertEqual(info_resp.status, 200)
        info = await info_resp.json()
        self.assertIn("share_url", info)

        raw_events: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        loop = asyncio.get_running_loop()
        raw_client = TCPClient(
            on_event=lambda t, p: loop.call_soon_threadsafe(raw_events.put_nowait, (t, p))
        )
        ok, _ = raw_client.connect("127.0.0.1", self.tcp_server.port, "DesktopRaw")
        self.assertTrue(ok)

        try:
            async with self.http_client.ws_connect("/ws") as ws1, self.http_client.ws_connect("/ws") as ws2:
                await ws1.send_json({"type": "AUTH", "payload": {"nickname": "Phone1"}})
                await self._recv_until(ws1, MsgType.AUTH_OK)

                await ws2.send_json({"type": "AUTH", "payload": {"nickname": "Phone2"}})
                await self._recv_until(ws2, MsgType.AUTH_OK)

                t0 = time.monotonic()
                await ws1.send_json(
                    {
                        "type": "ROOM_MSG",
                        "payload": {"room": "General", "text": "Hello from Phone1!", "client_id": "m1"},
                    }
                )

                p2_msg = await self._recv_until(
                    ws2, MsgType.ROOM_MSG, lambda p: p.get("text") == "Hello from Phone1!"
                )
                self.assertEqual(p2_msg["sender"], "Phone1")
                self.assertLess(time.monotonic() - t0, 0.5)

                # Raw TCP client also received it
                while True:
                    ev_t, ev_p = await asyncio.wait_for(raw_events.get(), timeout=0.5)
                    if ev_t == MsgType.ROOM_MSG and ev_p.get("text") == "Hello from Phone1!":
                        break

                # Now raw TCP client replies and both WS clients receive within 500ms
                t1 = time.monotonic()
                raw_client.send_room_message("General", "Reply from DesktopRaw")
                r1 = await self._recv_until(
                    ws1, MsgType.ROOM_MSG, lambda p: p.get("text") == "Reply from DesktopRaw"
                )
                r2 = await self._recv_until(
                    ws2, MsgType.ROOM_MSG, lambda p: p.get("text") == "Reply from DesktopRaw"
                )
                self.assertEqual(r1["sender"], "DesktopRaw")
                self.assertEqual(r2["sender"], "DesktopRaw")
                self.assertLess(time.monotonic() - t1, 0.5)
        finally:
            raw_client.disconnect(silent=True)

    async def test_reconnect_catchup_and_http_file_download(self) -> None:
        raw_client = TCPClient()
        ok, _ = raw_client.connect("127.0.0.1", self.tcp_server.port, "RawSender")
        self.assertTrue(ok)
        try:
            async with self.http_client.ws_connect("/ws") as ws:
                await ws.send_json({"type": "AUTH", "payload": {"nickname": "MobileUser"}})
                auth1 = await self._recv_until(ws, MsgType.AUTH_OK)
                resume_token = auth1["resume_token"]

                raw_client.send_room_message("General", "Before disconnect")
                before = await self._recv_until(
                    ws, MsgType.ROOM_MSG, lambda p: p.get("text") == "Before disconnect"
                )
                last_ts = before["ts"]

            # MobileUser disconnected; RawSender sends a message and a file while offline
            await asyncio.sleep(0.05)
            raw_client.send_room_message("General", "Missed while offline")
            file_bytes = b"CN-LAB-ATTACHMENT-DATA"
            ok_f, err_f = raw_client.send_file_bytes(
                "room", "General", "notes.txt", file_bytes, "text/plain"
            )
            self.assertTrue(ok_f, err_f)
            await asyncio.sleep(0.08)

            # Reconnect with since=last_ts and resume_token -> receives ONLY missed messages
            async with self.http_client.ws_connect("/ws") as ws_re:
                await ws_re.send_json(
                    {
                        "type": "AUTH",
                        "payload": {
                            "nickname": "MobileUser",
                            "since": last_ts,
                            "resume_token": resume_token,
                        },
                    }
                )
                auth_ok = await self._recv_until(ws_re, MsgType.AUTH_OK)
                missed_texts = [
                    m.get("text") or m.get("filename")
                    for m in auth_ok["history"]["General"]
                ]
                self.assertNotIn("Before disconnect", missed_texts)
                self.assertIn("Missed while offline", missed_texts)
                self.assertIn("notes.txt", missed_texts)

                file_entry = next(
                    m for m in auth_ok["history"]["General"] if m.get("filename") == "notes.txt"
                )
                dl = await self.http_client.get(f"/api/files/{file_entry['file_id']}")
                self.assertEqual(dl.status, 200)
                self.assertEqual(await dl.read(), file_bytes)
        finally:
            raw_client.disconnect(silent=True)

    def test_extract_tunnel_url(self) -> None:
        line = "2026-12-12T15:00:00Z INF |  https://silver-maple-lab-42.trycloudflare.com  |"
        self.assertEqual(
            extract_tunnel_url(line),
            "https://silver-maple-lab-42.trycloudflare.com",
        )
        self.assertIsNone(extract_tunnel_url("INF Starting tunnel on 127.0.0.1:8080"))

    async def test_svg_upload_served_as_attachment_with_csp(self) -> None:
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'
        raw_client = TCPClient()
        ok, _ = raw_client.connect("127.0.0.1", self.tcp_server.port, "SvgSender")
        self.assertTrue(ok)
        try:
            async with self.http_client.ws_connect("/ws") as ws:
                await ws.send_json({"type": "AUTH", "payload": {"nickname": "WebReader"}})
                await self._recv_until(ws, MsgType.AUTH_OK)

                # Spoof image/png from client, server must detect image/svg+xml and sandbox it
                ok_f, err_f = raw_client.send_file_bytes(
                    "room", "General", "evil.svg", svg_bytes, "image/png"
                )
                self.assertTrue(ok_f, err_f)
                ev = await self._recv_until(
                    ws, MsgType.FILE_MSG, lambda p: p.get("filename") == "evil.svg"
                )
                self.assertEqual(ev["mime_type"], "image/svg+xml")

                dl = await self.http_client.get(f"/api/files/{ev['file_id']}")
                self.assertEqual(dl.status, 200)
                self.assertTrue(dl.headers["Content-Disposition"].startswith("attachment;"))
                self.assertEqual(
                    dl.headers.get("Content-Security-Policy"), "default-src 'none'; sandbox"
                )
                self.assertEqual(dl.headers.get("X-Content-Type-Options"), "nosniff")
        finally:
            raw_client.disconnect(silent=True)

    async def test_ws_origin_check_rejects_cross_origin(self) -> None:
        resp = await self.http_client.get(
            "/ws", headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(resp.status, 403)

    async def test_gateway_nonblocking_send(self) -> None:
        async with self.http_client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "AUTH", "payload": {"nickname": "GatewayUser"}})
            await self._recv_until(ws, MsgType.AUTH_OK)

            await ws.send_json(
                {"type": "ROOM_MSG", "payload": {"room": "General", "text": "Async send ok"}}
            )
            echo = await self._recv_until(
                ws, MsgType.ROOM_MSG, lambda p: p.get("text") == "Async send ok"
            )
            self.assertEqual(echo["sender"], "GatewayUser")

        # Reconnecting without resume_token returns structured AUTH_ERROR code
        async with self.http_client.ws_connect("/ws") as ws2:
            await ws2.send_json({"type": "AUTH", "payload": {"nickname": "GatewayUser"}})
            err = await self._recv_until(ws2, MsgType.AUTH_ERROR)
            self.assertEqual(err.get("code"), "NICKNAME_CLAIMED")

    async def test_ping_uses_single_clock_and_returns_sane_rtt(self) -> None:
        async with self.http_client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "AUTH", "payload": {"nickname": "PingUser"}})
            await self._recv_until(ws, MsgType.AUTH_OK)

            # Even if a browser sends a bogus clock value (e.g. performance.now()),
            # the gateway must stamp PING using its own perf_counter clock.
            await ws.send_json(
                {"type": "PING", "payload": {"sent_at": 1234567890.0}}
            )
            pong = await self._recv_until(ws, MsgType.PONG)
            rtt_ms = pong.get("rtt_ms")
            self.assertIsInstance(rtt_ms, (int, float))
            self.assertGreaterEqual(rtt_ms, 0.0)
            self.assertLess(rtt_ms, 5000.0)

    async def test_ws_chunked_upload_and_http_range_download(self) -> None:
        import base64

        chunk_size = 256 * 1024
        payload_bytes = (b"RANGE-TEST-CHUNK-" * 40000)[: (chunk_size * 2) + 5000]
        upload_id = "ws_range_01"

        async with self.http_client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "AUTH", "payload": {"nickname": "RangeUser"}})
            await self._recv_until(ws, MsgType.AUTH_OK)

            await ws.send_json(
                {
                    "type": MsgType.FILE_BEGIN,
                    "payload": {
                        "upload_id": upload_id,
                        "target_type": "room",
                        "target": "General",
                        "filename": "range_sample.bin",
                        "size": len(payload_bytes),
                        "mime_type": "application/octet-stream",
                        "caption": "Chunked WS test",
                    },
                }
            )
            ready = await self._recv_until(
                ws, MsgType.FILE_PROGRESS, lambda p: p.get("upload_id") == upload_id
            )
            self.assertEqual(ready.get("status"), "ready")

            idx = 0
            for offset in range(0, len(payload_bytes), chunk_size):
                chunk = payload_bytes[offset : offset + chunk_size]
                await ws.send_json(
                    {
                        "type": MsgType.FILE_CHUNK,
                        "payload": {
                            "upload_id": upload_id,
                            "index": idx,
                            "data_b64": base64.b64encode(chunk).decode("ascii"),
                        },
                    }
                )
                ack = await self._recv_until(
                    ws, MsgType.FILE_PROGRESS, lambda p: p.get("upload_id") == upload_id
                )
                self.assertEqual(ack.get("status"), "ack")
                idx += 1

            await ws.send_json(
                {"type": MsgType.FILE_END, "payload": {"upload_id": upload_id}}
            )
            fmsg = await self._recv_until(
                ws, MsgType.FILE_MSG, lambda p: p.get("filename") == "range_sample.bin"
            )
            file_id = fmsg["file_id"]

            ranged = await self.http_client.get(
                f"/api/files/{file_id}", headers={"Range": "bytes=100-199"}
            )
            self.assertEqual(ranged.status, 206)
            self.assertIn("bytes 100-199/", ranged.headers.get("Content-Range", ""))
            self.assertEqual(await ranged.read(), payload_bytes[100:200])

            full = await self.http_client.get(f"/api/files/{file_id}")
            self.assertEqual(full.status, 200)
            self.assertEqual(await full.read(), payload_bytes)

    async def test_api_info_qr_matches_share_url(self) -> None:
        from aiohttp.test_utils import TestClient, TestServer
        from shared.qr_utils import render_qr_svg

        target_url = "http://192.168.1.55:8080"
        app = create_gateway_app(
            tcp_host="127.0.0.1",
            tcp_port=self.tcp_server.port,
            uploads_dir=self.tcp_server.storage.uploads_dir,
            storage=self.tcp_server.storage,
            lan_urls=[target_url],
        )
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/info")
            self.assertEqual(resp.status, 200)
            info = await resp.json()
            self.assertEqual(info["share_url"], target_url)
            self.assertIsInstance(info["qr_svg"], str)
            self.assertTrue(info["qr_svg"].lstrip().startswith("<svg"))
            self.assertEqual(info["qr_svg"], render_qr_svg(target_url))
            self.assertIsNone(info["no_lan_message"])

    async def test_no_lan_ip_shows_friendly_message_no_broken_qr(self) -> None:
        from unittest.mock import patch
        from shared.qr_utils import NO_LAN_MESSAGE, build_join_url, format_join_box

        with patch("shared.qr_utils.get_lan_ipv4_addresses", return_value=[]):
            self.assertIsNone(build_join_url())
            box = format_join_box(None)
            self.assertIn(NO_LAN_MESSAGE, box)
            resp = await self.http_client.get("/api/info")
            self.assertEqual(resp.status, 200)
            info = await resp.json()
            self.assertIsNone(info["share_url"])
            self.assertIsNone(info["qr_svg"])
            self.assertEqual(info["no_lan_message"], NO_LAN_MESSAGE)

    def test_format_join_box_contains_url_and_qr(self) -> None:
        from shared.qr_utils import format_join_box

        url = "http://192.168.1.55:8080"
        box = format_join_box(url)
        self.assertIn(url, box)
        self.assertGreater(len(box.splitlines()), 10)

    async def test_ws_allows_forwarded_host_and_public_tunnel_origin(self) -> None:
        async with self.http_client.ws_connect(
            "/ws",
            headers={
                "Origin": "https://demo-tunnel.trycloudflare.com",
                "X-Forwarded-Host": "demo-tunnel.trycloudflare.com",
            },
        ) as ws:
            await ws.send_json({"type": "AUTH", "payload": {"nickname": "TunnelUser1"}})
            auth = await self._recv_until(ws, MsgType.AUTH_OK)
            self.assertEqual(auth["nickname"], "TunnelUser1")

        from web.gateway import PUBLIC_URL_KEY

        self.app[PUBLIC_URL_KEY] = "https://other-net.lhr.life"
        try:
            async with self.http_client.ws_connect(
                "/ws",
                headers={"Origin": "https://other-net.lhr.life"},
            ) as ws2:
                await ws2.send_json({"type": "AUTH", "payload": {"nickname": "TunnelUser2"}})
                auth2 = await self._recv_until(ws2, MsgType.AUTH_OK)
                self.assertEqual(auth2["nickname"], "TunnelUser2")
        finally:
            self.app[PUBLIC_URL_KEY] = ""


if __name__ == "__main__":
    unittest.main()

"""End-to-end tests for raw TCP framing, routing, persistence, security, and slow consumers."""

from __future__ import annotations

import base64
import queue
import socket
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from client.tcp_client import TCPClient
from server.tcp_server import TCPChatServer
from shared.config import MAX_ROOMS
from shared.protocol import MsgType, encode_frame, recv_frame, send_frame


class _ChunkedSocket:
    """Mock socket returning fixed small chunks to test partial/coalesced TCP reads."""

    def __init__(self, data: bytes, chunk_size: int = 1) -> None:
        self._data = data
        self._offset = 0
        self._chunk_size = chunk_size

    def recv(self, n: int) -> bytes:
        if self._offset >= len(self._data):
            return b""
        take = min(n, self._chunk_size, len(self._data) - self._offset)
        out = self._data[self._offset : self._offset + take]
        self._offset += take
        return out


class EventCollector:
    """Thread-safe queue wrapper for capturing TCPClient callbacks in tests."""

    def __init__(self) -> None:
        self.events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()

    def handler(self, ev_type: str, payload: dict[str, Any]) -> None:
        self.events.put((ev_type, payload))

    def wait_for(
        self, expected_type: str, predicate: Any = None, timeout: float = 3.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        buffered: list[tuple[str, dict[str, Any]]] = []
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out waiting for event {expected_type}")
                ev_type, payload = self.events.get(timeout=remaining)
                if ev_type == expected_type and (predicate is None or predicate(payload)):
                    return payload
                buffered.append((ev_type, payload))
        finally:
            for item in buffered:
                self.events.put(item)

    def drain(self) -> list[tuple[str, dict[str, Any]]]:
        items: list[tuple[str, dict[str, Any]]] = []
        while True:
            try:
                items.append(self.events.get_nowait())
            except queue.Empty:
                return items


class TestTCPChat(unittest.TestCase):
    """Integration tests against a live TCPChatServer on 127.0.0.1."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.bans_file = Path(self.tmpdir.name) / "bans.json"
        self.db_file = Path(self.tmpdir.name) / "chat.db"
        self.uploads_dir = Path(self.tmpdir.name) / "uploads"
        self.server = TCPChatServer(
            host="127.0.0.1",
            port=0,
            admin_password="secret",
            bans_file=self.bans_file,
            db_file=self.db_file,
            uploads_dir=self.uploads_dir,
            idle_timeout=30.0,
            log_callback=lambda _line: None,
        )
        self.server.start(blocking=False)
        self.port = self.server.port
        self.clients: list[TCPClient] = []

    def tearDown(self) -> None:
        for client in self.clients:
            client.disconnect(silent=True)
        self.server.stop()
        self.tmpdir.cleanup()

    def _connect_client(
        self,
        nickname: str,
        is_admin: bool = False,
        password: str = "",
        since: int | None = None,
        resume_token: str | None = None,
        client_ip: str | None = None,
    ) -> tuple[TCPClient, EventCollector, dict[str, Any]]:
        collector = EventCollector()
        client = TCPClient(on_event=collector.handler)
        ok, res = client.connect(
            host="127.0.0.1",
            port=self.port,
            nickname=nickname,
            is_admin=is_admin,
            password=password,
            since=since,
            resume_token=resume_token,
            client_ip=client_ip,
        )
        self.assertTrue(ok, f"Expected {nickname} to connect, got: {res}")
        assert isinstance(res, dict)
        self.clients.append(client)
        return client, collector, res

    def test_framing_roundtrip_and_partial_reads(self) -> None:
        f1 = encode_frame(MsgType.ROOM_MSG, {"room": "General", "text": "Hello"})
        f2 = encode_frame(MsgType.DM_MSG, {"to": "Bob", "text": "Sticky packet test!"})
        sock = _ChunkedSocket(f1 + f2, chunk_size=1)

        msg1, n1 = recv_frame(sock)  # type: ignore[arg-type]
        msg2, n2 = recv_frame(sock)  # type: ignore[arg-type]
        eof, n3 = recv_frame(sock)   # type: ignore[arg-type]

        self.assertEqual(
            msg1, {"type": MsgType.ROOM_MSG, "payload": {"room": "General", "text": "Hello"}}
        )
        self.assertEqual(n1, len(f1))
        self.assertEqual(
            msg2,
            {"type": MsgType.DM_MSG, "payload": {"to": "Bob", "text": "Sticky packet test!"}},
        )
        self.assertEqual(n2, len(f2))
        self.assertIsNone(eof)
        self.assertEqual(n3, 0)

    def test_auth_and_duplicate_nickname(self) -> None:
        _, _, auth_ok = self._connect_client("Alice")
        self.assertIn("General", auth_ok["rooms"])

        dup = TCPClient()
        ok, err = dup.connect("127.0.0.1", self.port, "alice")
        self.assertFalse(ok)
        self.assertIn("belongs to someone else", str(err).lower())

        # Reserved nicknames rejected
        sys_client = TCPClient()
        ok_res, err_res = sys_client.connect("127.0.0.1", self.port, "System")
        self.assertFalse(ok_res)
        self.assertIn("reserved", str(err_res).lower())

    def test_room_broadcast_and_custom_room(self) -> None:
        alice, _, _ = self._connect_client("Alice")
        bob, bob_ev, _ = self._connect_client("Bob")

        self.assertTrue(alice.send_room_message("General", "Hi everyone!", client_id="c1"))
        msg = bob_ev.wait_for(MsgType.ROOM_MSG, lambda p: p.get("sender") == "Alice")
        self.assertEqual(msg["text"], "Hi everyone!")
        self.assertEqual(msg["room"], "General")
        self.assertEqual(msg.get("client_id"), "c1")
        self.assertIsInstance(msg.get("ts"), int)
        self.assertTrue(str(msg.get("iso_ts", "")).endswith("Z"))

        self.assertTrue(alice.create_room("Project Team"))
        presence = bob_ev.wait_for(
            MsgType.PRESENCE, lambda p: "Project Team" in p.get("rooms", [])
        )
        self.assertIn("Project Team", presence["rooms"])
        self.assertTrue(bob.send_room_message("Project Team", "Custom room works"))

    def test_private_dm_isolation(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")
        bob, bob_ev, _ = self._connect_client("Bob")
        _, charlie_ev, _ = self._connect_client("Charlie")

        time.sleep(0.08)
        charlie_ev.drain()

        self.assertTrue(alice.send_dm("Bob", "Secret message"))
        bob_dm = bob_ev.wait_for(MsgType.DM_MSG, lambda p: p.get("text") == "Secret message")
        alice_echo = alice_ev.wait_for(
            MsgType.DM_MSG, lambda p: p.get("text") == "Secret message"
        )
        self.assertEqual(bob_dm["from"], "Alice")
        self.assertEqual(alice_echo["to"], "Bob")

        time.sleep(0.12)
        charlie_dms = [ev for ev in charlie_ev.drain() if ev[0] == MsgType.DM_MSG]
        self.assertEqual(charlie_dms, [], "Charlie must NOT receive private DM")

    def test_file_transfer_integrity(self) -> None:
        alice, _, _ = self._connect_client("Alice")
        bob, bob_ev, _ = self._connect_client("Bob")
        _, charlie_ev, _ = self._connect_client("Charlie")

        sample_bytes = bytes(range(256)) * 40
        src_path = Path(self.tmpdir.name) / "packet_sample.bin"
        src_path.write_bytes(sample_bytes)

        ok, err = alice.send_file("dm", "Bob", src_path, caption="Lab trace")
        self.assertTrue(ok, err)

        received = bob_ev.wait_for(
            MsgType.FILE_MSG, lambda p: p.get("filename") == "packet_sample.bin"
        )
        self.assertNotIn("data_b64", received)
        self.assertEqual(received["caption"], "Lab trace")
        self.assertTrue(received.get("file_id"))

        # Fetch full binary payload on demand via FILE_GET
        self.assertTrue(bob.request_file(received["file_id"]))
        fdata = bob_ev.wait_for(
            MsgType.FILE_DATA, lambda p: p.get("file_id") == received["file_id"]
        )
        decoded = base64.b64decode(fdata["data_b64"].encode("ascii"))
        self.assertEqual(decoded, sample_bytes)

        time.sleep(0.12)
        charlie_files = [ev for ev in charlie_ev.drain() if ev[0] == MsgType.FILE_MSG]
        self.assertEqual(charlie_files, [], "Charlie must NOT receive DM file")

    def test_typing_reactions_and_ping(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")
        bob, bob_ev, _ = self._connect_client("Bob")

        self.assertTrue(alice.send_typing("room", "General", True))
        typing_ev = bob_ev.wait_for(
            MsgType.TYPING, lambda p: p.get("nickname") == "Alice"
        )
        self.assertTrue(typing_ev["is_typing"])

        self.assertTrue(alice.send_room_message("General", "React to me!"))
        msg = bob_ev.wait_for(MsgType.ROOM_MSG, lambda p: p.get("text") == "React to me!")
        msg_id = msg["msg_id"]

        self.assertTrue(bob.send_reaction(msg_id, "🔥"))
        react1 = alice_ev.wait_for(
            MsgType.REACT_UPDATE, lambda p: p.get("msg_id") == msg_id
        )
        self.assertEqual(react1["reactions"].get("🔥"), ["Bob"])

        self.assertTrue(bob.send_reaction(msg_id, "🔥"))
        react2 = alice_ev.wait_for(
            MsgType.REACT_UPDATE,
            lambda p: p.get("msg_id") == msg_id and "🔥" not in p.get("reactions", {}),
        )
        self.assertEqual(react2["reactions"], {})

        self.assertTrue(alice.send_ping())
        pong = alice_ev.wait_for(MsgType.PONG)
        self.assertIsNotNone(pong.get("rtt_ms"))
        self.assertGreaterEqual(alice.get_stats()["frames_sent"], 3)

    def test_admin_auth_kick_ban_unban_persistence(self) -> None:
        bad_admin = TCPClient()
        ok, err = bad_admin.connect(
            "127.0.0.1", self.port, "Boss", is_admin=True, password="wrong"
        )
        self.assertFalse(ok)
        self.assertIn("incorrect admin password", str(err).lower())

        admin, admin_ev, _ = self._connect_client("Boss", is_admin=True, password="secret")
        bob, bob_ev, _ = self._connect_client("Bob")
        charlie, charlie_ev, charlie_auth = self._connect_client("Charlie")
        charlie_token = charlie_auth["resume_token"]

        bob.admin_kick("Charlie", "nope")
        err_ev = bob_ev.wait_for(MsgType.ERROR)
        self.assertIn("admin", err_ev["message"].lower())

        admin.admin_kick("Bob", "Disruptive")
        kicked = bob_ev.wait_for(MsgType.KICKED)
        self.assertEqual(kicked["reason"], "Disruptive")

        admin.admin_ban("Charlie", "Spamming")
        banned = charlie_ev.wait_for(MsgType.BANNED)
        self.assertEqual(banned["reason"], "Spamming")
        ban_list_ev = admin_ev.wait_for(MsgType.BAN_LIST)
        self.assertEqual(len(ban_list_ev["bans"]), 1)
        self.assertTrue(self.bans_file.exists())

        charlie_retry = TCPClient()
        ok2, err2 = charlie_retry.connect("127.0.0.1", self.port, "Charlie")
        self.assertFalse(ok2)
        self.assertIn("banned", str(err2).lower())

        admin.admin_unban("Charlie")
        admin_ev.wait_for(MsgType.BAN_LIST, lambda p: len(p.get("bans", [])) == 0)
        charlie_new, _, _ = self._connect_client("Charlie", resume_token=charlie_token)
        self.assertTrue(charlie_new.connected)

    # ------------------------------------------------------------------
    # Phase 5 New Bug-Fix & Hardening Tests
    # ------------------------------------------------------------------

    def test_oversized_history_no_ghost_nickname_and_file_get(self) -> None:
        alice, alice_ev, alice_auth = self._connect_client("Alice")
        alice_token = alice_auth["resume_token"]
        big_bytes = b"A" * (3 * 1024 * 1024)
        for i in range(4):
            ok, err = alice.send_file_bytes(
                "room", "General", f"big_{i}.bin", big_bytes, "application/octet-stream"
            )
            self.assertTrue(ok, err)
            ev = alice_ev.wait_for(
                MsgType.FILE_MSG, lambda p, idx=i: p.get("filename") == f"big_{idx}.bin"
            )
            last_file_id = ev["file_id"]

        alice.disconnect(silent=True)

        # Reconnect with same nickname: AUTH_OK omits data_b64 so it stays under MAX_FRAME_SIZE
        alice2, alice2_ev, auth_ok = self._connect_client("Alice", resume_token=alice_token)
        self.assertTrue(alice2.connected)
        general_hist = auth_ok["history"]["General"]
        self.assertTrue(len(general_hist) >= 4)
        for item in general_hist:
            self.assertNotIn("data_b64", item)

        # Download attachment on demand via FILE_GET
        self.assertTrue(alice2.request_file(last_file_id))
        fdata = alice2_ev.wait_for(
            MsgType.FILE_DATA, lambda p: p.get("file_id") == last_file_id
        )
        self.assertEqual(base64.b64decode(fdata["data_b64"]), big_bytes)

    def test_malformed_payloads_return_error_and_keep_connection(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")

        # Malformed file_size + invalid base64
        alice.send(
            MsgType.FILE_MSG,
            {
                "target_type": "room",
                "target": "General",
                "filename": "bad.bin",
                "file_size": "not-an-int",
                "data_b64": "!!!not_base64!!!",
            },
        )
        err1 = alice_ev.wait_for(MsgType.ERROR)
        self.assertIn("base64", err1["message"].lower())

        # Oversize text (> 4000 chars)
        alice.send_room_message("General", "x" * 4500)
        err2 = alice_ev.wait_for(MsgType.ERROR)
        self.assertIn("4000", err2["message"])

        # Connection must still be alive
        self.assertTrue(alice.send_room_message("General", "Still alive!"))
        ok_msg = alice_ev.wait_for(
            MsgType.ROOM_MSG, lambda p: p.get("text") == "Still alive!"
        )
        self.assertEqual(ok_msg["text"], "Still alive!")

    def test_join_room_validation_and_room_cap(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")

        # Huge / invalid room name rejected
        alice.join_room("R" * 200)
        err1 = alice_ev.wait_for(MsgType.ERROR)
        self.assertIn("room name", err1["message"].lower())

        # Non-existent room not auto-created on JOIN_ROOM
        alice.join_room("GhostRoom")
        err2 = alice_ev.wait_for(MsgType.ERROR)
        self.assertIn("does not exist", err2["message"].lower())

        # Enforce MAX_ROOMS cap without tripping the per-connection flood rate limit
        current_count = len(self.server.rooms)
        for idx in range(MAX_ROOMS - current_count - 1):
            self.server.storage.create_room(f"ExtraRoom_{idx}")
        self.server.rooms = self.server.storage.list_rooms()

        self.assertTrue(alice.create_room("LastAllowedRoom"))
        alice_ev.wait_for(
            MsgType.PRESENCE, lambda p: len(p.get("rooms", [])) == MAX_ROOMS
        )

        alice.create_room("OneTooMany")
        err3 = alice_ev.wait_for(MsgType.ERROR)
        self.assertIn("maximum room limit", err3["message"].lower())

    def test_slow_consumer_does_not_block_other_clients(self) -> None:
        # Raw socket client that authenticates and then stops reading
        slow_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        slow_sock.connect(("127.0.0.1", self.port))
        try:
            send_frame(slow_sock, MsgType.AUTH, {"nickname": "SlowPhone"})
            resp, _ = recv_frame(slow_sock)
            self.assertEqual(resp["type"], MsgType.AUTH_OK)  # type: ignore[index]

            alice, _, _ = self._connect_client("Alice")
            bob, bob_ev, _ = self._connect_client("Bob")

            t0 = time.monotonic()
            for i in range(20):
                alice.send_room_message("General", f"Burst {i} " + ("Z" * 3500))
            bob_ev.wait_for(
                MsgType.ROOM_MSG,
                lambda p: str(p.get("text", "")).startswith("Burst 19"),
                timeout=2.0,
            )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.5, "Slow consumer stalled broadcast delivery")
        finally:
            slow_sock.close()

    def test_idle_timeout_and_ping_keepalive(self) -> None:
        short_srv = TCPChatServer(
            host="127.0.0.1",
            port=0,
            admin_password="pw",
            bans_file=Path(self.tmpdir.name) / "bans_idle.json",
            persist=False,
            idle_timeout=0.6,
            log_callback=lambda _: None,
        )
        short_srv.start(blocking=False)
        try:
            silent = TCPClient()
            ok1, _ = silent.connect("127.0.0.1", short_srv.port, "SilentUser")
            self.assertTrue(ok1)

            active_ev = EventCollector()
            active = TCPClient(on_event=active_ev.handler)
            ok2, _ = active.connect("127.0.0.1", short_srv.port, "ActiveUser")
            self.assertTrue(ok2)

            # Keep ActiveUser alive with PING while SilentUser goes idle
            for _ in range(4):
                time.sleep(0.25)
                active.send_ping()

            self.assertFalse(silent.connected, "Idle client should have been dropped")
            self.assertTrue(active.connected, "PINGing client should stay connected")
            active.disconnect(silent=True)
        finally:
            short_srv.stop()

    def test_dm_reaction_authorization(self) -> None:
        alice, _, _ = self._connect_client("Alice")
        bob, bob_ev, _ = self._connect_client("Bob")
        charlie, charlie_ev, _ = self._connect_client("Charlie")

        alice.send_dm("Bob", "Private note")
        dm = bob_ev.wait_for(MsgType.DM_MSG, lambda p: p.get("text") == "Private note")

        # Charlie attempts to react to Alice<->Bob DM
        charlie.send_reaction(dm["msg_id"], "👍")
        err = charlie_ev.wait_for(MsgType.ERROR)
        self.assertIn("not authorized", err["message"].lower())

    def test_utc_timestamp_timezone_conversion(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")
        alice.send_room_message("General", "Timezone check")
        msg = alice_ev.wait_for(
            MsgType.ROOM_MSG, lambda p: p.get("text") == "Timezone check"
        )
        ts_ms = msg["ts"]
        utc_dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
        tokyo_dt = utc_dt.astimezone(timezone(timedelta(hours=9)))
        ny_dt = utc_dt.astimezone(timezone(timedelta(hours=-5)))
        self.assertEqual(int((tokyo_dt - ny_dt).total_seconds()), 0)
        self.assertNotEqual(tokyo_dt.utcoffset(), ny_dt.utcoffset())

    def test_sqlite_persistence_across_restart_and_history_pagination(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")
        for i in range(5):
            alice.send_room_message("General", f"Persist {i}")
            alice_ev.wait_for(MsgType.ROOM_MSG, lambda p, idx=i: p.get("text") == f"Persist {idx}")
        alice.disconnect(silent=True)
        self.server.stop()

        # Restart new server pointing to same SQLite DB
        self.server = TCPChatServer(
            host="127.0.0.1",
            port=0,
            admin_password="secret",
            bans_file=self.bans_file,
            db_file=self.db_file,
            uploads_dir=self.uploads_dir,
            log_callback=lambda _: None,
        )
        self.server.start(blocking=False)
        self.port = self.server.port

        bob, bob_ev, auth_ok = self._connect_client("Bob")
        texts = [m["text"] for m in auth_ok["history"]["General"] if "text" in m]
        for i in range(5):
            self.assertIn(f"Persist {i}", texts)

        # Test HISTORY_GET pagination
        bob.request_history("room", "General", limit=2)
        hdata = bob_ev.wait_for(MsgType.HISTORY_DATA)
        self.assertEqual(len(hdata["messages"]), 2)
        self.assertTrue(hdata["has_more"])

    # ------------------------------------------------------------------
    # Phase 1 Security & Correctness Tests
    # ------------------------------------------------------------------

    def test_admin_auth_failures_do_not_block_normal_users(self) -> None:
        for _ in range(6):
            bad = TCPClient()
            ok, _ = bad.connect(
                "127.0.0.1",
                self.port,
                "Boss",
                is_admin=True,
                password="wrong",
                client_ip="10.0.0.99",
            )
            self.assertFalse(ok)

        normal, _, _ = self._connect_client("NormalUser", client_ip="10.0.0.99")
        self.assertTrue(normal.connected)

    def test_nickname_claim_blocks_takeover_and_dm_leak(self) -> None:
        alice, _, alice_auth = self._connect_client("Alice")
        bob, bob_ev, _ = self._connect_client("Bob")
        alice_token = alice_auth["resume_token"]
        self.assertTrue(alice_token)

        bob.send_dm("Alice", "Confidential DM")
        bob_ev.wait_for(MsgType.DM_MSG)
        alice.disconnect(silent=True)

        attacker = TCPClient()
        ok, err = attacker.connect("127.0.0.1", self.port, "alice", since=0)
        self.assertFalse(ok)
        self.assertIn("belongs to someone else", str(err).lower())

        alice2, _, auth2 = self._connect_client(
            "Alice", since=0, resume_token=alice_token
        )
        self.assertTrue(alice2.connected)
        self.assertIn("Bob", auth2["dm_history"])

    def test_active_nickname_blocks_duplicate_entry_even_with_token(self) -> None:
        alice1, _, auth1 = self._connect_client("Alice")
        token = auth1["resume_token"]

        # Second login while Alice is active must be rejected even with valid token
        dup = TCPClient()
        ok, err = dup.connect("127.0.0.1", self.port, "alice", resume_token=token)
        self.assertFalse(ok)
        self.assertEqual(dup.last_auth_error_code, "NICKNAME_TAKEN")
        self.assertIn("already active", str(err).lower())
        self.assertTrue(alice1.connected)

        # Duplicate active admin name also rejected
        adm1, _, _ = self._connect_client("Boss", is_admin=True, password="secret")
        adm2 = TCPClient()
        ok_adm, _ = adm2.connect("127.0.0.1", self.port, "Boss", is_admin=True, password="secret")
        self.assertFalse(ok_adm)
        self.assertEqual(adm2.last_auth_error_code, "NICKNAME_TAKEN")

        # After alice1 disconnects, alice2 can reconnect with resume_token
        alice1.disconnect(silent=True)
        time.sleep(0.05)
        alice2, _, _ = self._connect_client("Alice", resume_token=token)
        self.assertTrue(alice2.connected)
        adm1.disconnect(silent=True)

    def test_presence_hides_ip_from_non_admins(self) -> None:
        alice, _, alice_auth = self._connect_client("Alice")
        for u in alice_auth["users"]:
            self.assertNotIn("ip", u)

        admin, _, admin_auth = self._connect_client(
            "Boss", is_admin=True, password="secret"
        )
        self.assertTrue(all("ip" in u for u in admin_auth["users"]))
        alice.disconnect(silent=True)
        admin.disconnect(silent=True)

    # ------------------------------------------------------------------
    # Phase 3 Reliability Tests
    # ------------------------------------------------------------------

    def test_offline_dm_delivered_on_next_login(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")
        bob, _, bob_auth = self._connect_client("Bob")
        bob_token = bob_auth["resume_token"]
        bob.disconnect(silent=True)
        time.sleep(0.05)

        # Alice sends DM while Bob is offline
        self.assertTrue(alice.send_dm("Bob", "Read this when you are back"))
        echo = alice_ev.wait_for(
            MsgType.DM_MSG, lambda p: p.get("text") == "Read this when you are back"
        )
        self.assertTrue(echo.get("offline_queued"))

        # Bob logs back in -> receives offline DM in dm_history
        bob2, _, bob2_auth = self._connect_client("Bob", resume_token=bob_token)
        self.assertIn("Alice", bob2_auth["dm_history"])
        texts = [m.get("text") for m in bob2_auth["dm_history"]["Alice"]]
        self.assertIn("Read this when you are back", texts)

    def test_nickname_whitespace_normalization_and_no_join_spam(self) -> None:
        alice, _, alice_auth = self._connect_client("Ali  Khan")
        self.assertEqual(alice.nickname, "Ali Khan")
        token = alice_auth["resume_token"]

        bob, bob_ev, _ = self._connect_client("Bob")
        time.sleep(0.05)
        bob_ev.drain()

        # Rapid disconnect & reconnect within 30s -> no "joined the chat" spam
        alice.disconnect(silent=True)
        time.sleep(0.05)
        alice2, _, _ = self._connect_client("Ali Khan", resume_token=token)
        self.assertTrue(alice2.connected)
        time.sleep(0.1)
        joined_msgs = [
            ev
            for ev in bob_ev.drain()
            if ev[0] == MsgType.SYSTEM_MSG and "joined the chat" in ev[1].get("text", "")
        ]
        self.assertEqual(joined_msgs, [])

    def test_chunked_upload_and_download_multi_chunk(self) -> None:
        import hashlib
        import io
        from PIL import Image
        from shared.config import FILE_CHUNK_SIZE

        alice, _, _ = self._connect_client("Alice")
        bob, bob_ev, _ = self._connect_client("Bob")

        # ~1.1 MB payload (5 chunks at 256 KB each)
        sample_size = (FILE_CHUNK_SIZE * 4) + 54321
        sample_bytes = (b"0123456789ABCDEF" * ((sample_size // 16) + 1))[:sample_size]
        expected_sha = hashlib.sha256(sample_bytes).hexdigest()
        src_path = Path(self.tmpdir.name) / "multi_chunk.bin"
        src_path.write_bytes(sample_bytes)

        progress_updates: list[tuple[int, int]] = []
        ok, err = alice.send_file_chunked(
            "room",
            "General",
            src_path,
            caption="Multi-chunk test",
            on_progress=lambda sent, total, _spd: progress_updates.append((sent, total)),
        )
        self.assertTrue(ok, err)
        self.assertGreaterEqual(len(progress_updates), 5)
        self.assertEqual(progress_updates[-1], (sample_size, sample_size))

        fmsg = bob_ev.wait_for(
            MsgType.FILE_MSG, lambda p: p.get("filename") == "multi_chunk.bin"
        )
        self.assertEqual(fmsg["file_size"], sample_size)
        self.assertEqual(fmsg["sha256"], expected_sha)
        self.assertNotIn("data_b64", fmsg)

        dest_path = Path(self.tmpdir.name) / "downloaded_multi.bin"
        dl_updates: list[tuple[int, int]] = []
        ok_dl, err_dl = bob.download_file(
            fmsg["file_id"],
            dest_path,
            on_progress=lambda rec, total, _spd: dl_updates.append((rec, total)),
        )
        self.assertTrue(ok_dl, err_dl)
        self.assertEqual(dest_path.read_bytes(), sample_bytes)
        self.assertGreaterEqual(len(dl_updates), 5)

        # Also verify inline thumbnail is generated for chunked PNG image upload
        img_buf = io.BytesIO()
        Image.new("RGB", (320, 240), color=(20, 120, 220)).save(img_buf, format="PNG")
        img_path = Path(self.tmpdir.name) / "thumb_test.png"
        img_path.write_bytes(img_buf.getvalue())
        ok_img, err_img = alice.send_file_chunked("room", "General", img_path)
        self.assertTrue(ok_img, err_img)
        img_msg = bob_ev.wait_for(
            MsgType.FILE_MSG, lambda p: p.get("filename") == "thumb_test.png"
        )
        self.assertEqual(img_msg["mime_type"], "image/png")
        self.assertTrue(img_msg.get("thumb_b64"))
        thumb_bytes = base64.b64decode(img_msg["thumb_b64"].encode("ascii"))
        self.assertGreater(len(thumb_bytes), 0)

    def test_chunked_upload_abort_mid_transfer(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")
        _, bob_ev, _ = self._connect_client("Bob")
        upload_id = "abort_mid_01"

        self.assertTrue(
            alice.send(
                MsgType.FILE_BEGIN,
                {
                    "upload_id": upload_id,
                    "target_type": "room",
                    "target": "General",
                    "filename": "aborted.bin",
                    "size": 1024,
                    "mime_type": "application/octet-stream",
                },
            )
        )
        ready = alice_ev.wait_for(
            MsgType.FILE_PROGRESS,
            lambda p: p.get("upload_id") == upload_id and p.get("status") == "ready",
        )
        self.assertEqual(ready["status"], "ready")

        chunk = base64.b64encode(b"A" * 256).decode("ascii")
        for idx in range(2):
            self.assertTrue(
                alice.send(
                    MsgType.FILE_CHUNK,
                    {"upload_id": upload_id, "index": idx, "data_b64": chunk},
                )
            )
            alice_ev.wait_for(
                MsgType.FILE_PROGRESS,
                lambda p: p.get("upload_id") == upload_id
                and p.get("status") == "ack"
                and p.get("index") == idx,
            )

        self.assertTrue(alice.send(MsgType.FILE_ABORT, {"upload_id": upload_id}))
        aborted = alice_ev.wait_for(
            MsgType.FILE_PROGRESS,
            lambda p: p.get("upload_id") == upload_id and p.get("status") == "aborted",
        )
        self.assertEqual(aborted["status"], "aborted")
        time.sleep(0.1)
        self.assertEqual(
            [ev for ev in bob_ev.drain() if ev[0] == MsgType.FILE_MSG], []
        )
        self.assertEqual(list(self.server.storage.uploads_dir.glob(".part_*")), [])

    def test_over_limit_and_concurrent_upload_limits(self) -> None:
        from shared.config import MAX_CONCURRENT_UPLOADS_PER_USER, MAX_FILE_SIZE

        alice, alice_ev, _ = self._connect_client("Alice")

        # Over-limit FILE_BEGIN rejected
        self.assertTrue(
            alice.send(
                MsgType.FILE_BEGIN,
                {
                    "upload_id": "too_big_01",
                    "target_type": "room",
                    "target": "General",
                    "filename": "huge.bin",
                    "size": MAX_FILE_SIZE + 1,
                    "mime_type": "application/octet-stream",
                },
            )
        )
        err = alice_ev.wait_for(
            MsgType.ERROR, lambda p: p.get("upload_id") == "too_big_01"
        )
        self.assertIn("200 MB", err["message"])
        self.assertEqual(list(self.server.storage.uploads_dir.glob(".part_*")), [])

        # Fill concurrent upload slots
        for i in range(MAX_CONCURRENT_UPLOADS_PER_USER):
            uid = f"conc_{i}"
            self.assertTrue(
                alice.send(
                    MsgType.FILE_BEGIN,
                    {
                        "upload_id": uid,
                        "target_type": "room",
                        "target": "General",
                        "filename": f"c{i}.bin",
                        "size": 1024,
                        "mime_type": "application/octet-stream",
                    },
                )
            )
            alice_ev.wait_for(
                MsgType.FILE_PROGRESS,
                lambda p, u=uid: p.get("upload_id") == u and p.get("status") == "ready",
            )

        # Extra concurrent upload must be rejected
        self.assertTrue(
            alice.send(
                MsgType.FILE_BEGIN,
                {
                    "upload_id": "conc_overflow",
                    "target_type": "room",
                    "target": "General",
                    "filename": "extra.bin",
                    "size": 1024,
                    "mime_type": "application/octet-stream",
                },
            )
        )
        conc_err = alice_ev.wait_for(
            MsgType.ERROR, lambda p: p.get("upload_id") == "conc_overflow"
        )
        self.assertIn("concurrent", conc_err["message"].lower())

        # Clean up active uploads
        for i in range(MAX_CONCURRENT_UPLOADS_PER_USER):
            alice.send(MsgType.FILE_ABORT, {"upload_id": f"conc_{i}"})
        time.sleep(0.1)
        self.assertEqual(list(self.server.storage.uploads_dir.glob(".part_*")), [])

    def test_disconnect_mid_upload_cleans_partial_file(self) -> None:
        alice, alice_ev, _ = self._connect_client("Alice")
        upload_id = "disc_mid_01"

        self.assertTrue(
            alice.send(
                MsgType.FILE_BEGIN,
                {
                    "upload_id": upload_id,
                    "target_type": "room",
                    "target": "General",
                    "filename": "partial.bin",
                    "size": 2048,
                    "mime_type": "application/octet-stream",
                },
            )
        )
        alice_ev.wait_for(
            MsgType.FILE_PROGRESS,
            lambda p: p.get("upload_id") == upload_id and p.get("status") == "ready",
        )
        chunk = base64.b64encode(b"Z" * 512).decode("ascii")
        self.assertTrue(
            alice.send(
                MsgType.FILE_CHUNK,
                {"upload_id": upload_id, "index": 0, "data_b64": chunk},
            )
        )
        alice_ev.wait_for(
            MsgType.FILE_PROGRESS,
            lambda p: p.get("upload_id") == upload_id and p.get("status") == "ack",
        )

        # Abruptly disconnect mid-upload
        alice.disconnect(silent=True)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with self.server._uploads_lock:
                remaining = len(self.server._active_uploads)
            parts = list(self.server.storage.uploads_dir.glob(".part_*"))
            if remaining == 0 and not parts:
                break
            time.sleep(0.05)

        with self.server._uploads_lock:
            self.assertEqual(len(self.server._active_uploads), 0)
        self.assertEqual(list(self.server.storage.uploads_dir.glob(".part_*")), [])


if __name__ == "__main__":
    unittest.main()

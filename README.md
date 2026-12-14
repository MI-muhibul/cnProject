# TCP Messenger — Computer Network Lab Final Project

A multi-device **TCP Chatbox** with a **responsive Web Client** (phones & laptops via browser) and a **Messenger-style Desktop GUI** (PySide6) + **Terminal CLI**, all powered by **pure raw Python TCP sockets (`AF_INET`, `SOCK_STREAM`)** and **4-byte length-prefixed JSON framing**.

---

## 1. Architecture

```text
+-----------------------+     WebSocket (/ws)      +---------------------------+
| Phone / Laptop        | <======================> | web/gateway.py (aiohttp)  |
| Browser (HTML/CSS/JS) |   + HTTP /api/files      | 1 TCPClient per browser   |
+-----------------------+                          +-------------+-------------+
                                                                 |
                                           Raw TCP (4B len + JSON) |
                                                                 v
+-----------------------+     Raw TCP (4B len + JSON)     +------+--------------------+
| Desktop GUI           | <=============================> | server/tcp_server.py      |
| (client/ui/*.py)      |                                 | Multi-threaded TCP Server |
+-----------------------+                                 | (:55555)                  |
                                                          +------+--------------------+
+-----------------------+     Raw TCP (4B len + JSON)            |
| Terminal CLI          | <======================================+
| (run_cli_client.py)   |                                        |
+-----------------------+                                        v
                                                     SQLite (data/chat.db)
                                                     + data/uploads/ + data/bans.json
```

- **100% Genuine Raw TCP Core**: `server/tcp_server.py` and `client/tcp_client.py` use `socket.AF_INET` / `socket.SOCK_STREAM` directly with `[4-byte !I length][UTF-8 JSON]`.
- **Web Gateway (`web/gateway.py`)**: An `aiohttp` bridge where each connected browser WebSocket owns one real `TCPClient` connected to the TCP server. Browser, Desktop GUI, and CLI users chat together in the same rooms and DMs in real time.

---

## 2. Key Features

### Networking & Persistence
- **Length-Prefixed Wire Framing**: Prevents TCP stream fragmentation and coalesced ("sticky") frames.
- **Non-Blocking Bounded Writer Queues**: Each `ClientSession` has its own outbound queue + writer thread (`select` write timeout) so a slow phone on weak Wi-Fi cannot stall delivery to other users.
- **TCP Keepalive & Idle Timeout**: Enables `SO_KEEPALIVE` and evicts silent/half-open sockets after `--idle-timeout` (default `45s`; clients send `PING` every `5s`).
- **SQLite + Disk Persistence**: Rooms, room/DM messages, reactions, and admin audit logs persist in `data/chat.db`; uploaded attachments (up to **200 MB**) are streamed in 256 KB chunks (`FILE_BEGIN` → `FILE_CHUNK` → `FILE_END` / `FILE_ABORT` + `FILE_PROGRESS`, with SHA-256 verification) directly to temp files in `data/uploads/` and fetched on demand (`FILE_GET` chunked streaming or HTTP `GET /api/files/{file_id}` with `Range` support). Pass `--no-persist` for in-memory mode.
- **Desktop GUI (`client/ui/`)**: PySide6 (`Qt 6`) Cosmos-styled desktop client (`run_client.py`).
- **Offline DM Queueing & Auto-Reconnect**: DMs sent to offline users are persisted and delivered on their next login (`dm_history`); both web and desktop clients auto-reconnect with exponential backoff and `since` catch-up.

### Real-Time Web & Desktop UI/UX
- **Mobile-First Responsive Web UI (`web/static/`)**: Single-pane navigation on phones (`Chats → Conversation → Info`) with safe-area & `visualViewport` keyboard handling; 3-column Messenger layout on desktop.
- **Incremental Real-Time Updates**: Zero full-list re-renders; optimistic sends (`client_id`), smart auto-scroll (`"New messages ↓"` pill), exponential-backoff auto-reconnect (`1s → 15s`) with `since` missed-message catch-up, unread tab badges `(N) TCP Messenger`, 4s auto-expiring typing indicators.
- **Rich Chat Features**: Message grouping, date separators, failed-message retry, reply-to quotes, copy message, `@mention` highlights, clickable links, inline image thumbnails + native `<dialog>` lightbox, drag-and-drop / paste images, chunked 200 MB upload/download progress & cancel, native `popover` emoji & reaction pickers, in-conversation search, paginated `"Load older messages"`, Light/Dark mode (`prefers-color-scheme` + manual toggle).
- **CN Lab Network Inspector**: Live gateway-side TCP socket state (`ESTABLISHED`), local/remote `IP:Port`, RTT latency (`PING`/`PONG`), TX/RX frame & byte counters, and live wire frame log.

---

## 3. Project Structure

```text
cnProject/
├── README.md
├── requirements.txt
├── run_server.py               # Raw TCP server entry point
├── run_web.py                  # Web Gateway (+ optional --with-server)
├── run_client.py               # Desktop PySide6 GUI client
├── run_cli_client.py           # Interoperable terminal CLI client
├── shared/
│   ├── config.py               # Ports, limits (200 MB, 256 KB chunks), security & DB constants
│   ├── design_tokens.py        # Shared light/dark colors, type/spacing scales, shadows & motion
│   ├── protocol.py             # 4-byte length-prefixed JSON framing & MsgType
│   └── qr_utils.py             # Real LAN IPv4 discovery & segno QR rendering (SVG/PNG/terminal)
├── server/
│   ├── ban_manager.py          # Persistent JSON ban list (nickname + optional IP)
│   ├── client_session.py       # Bounded writer queue, keepalive, rate limiter
│   ├── storage.py              # SQLite + disk uploads + audit log
│   └── tcp_server.py           # Multi-threaded TCP server & router
├── web/
│   ├── gateway.py              # aiohttp WebSocket <-> TCPClient bridge & /api/files
│   └── static/
│       ├── index.html          # Semantic HTML5 + native <dialog> & popover UI
│       ├── style.css           # Responsive mobile-first + light-dark() theme
│       └── app.js              # Real-time incremental SPA client
├── client/
│   ├── tcp_client.py           # Raw TCP client + chunked file transfer + generation-safe reconnect
│   ├── cli_client.py           # Terminal CLI client (/sendfile, /download, /cancel)
│   └── ui/                     # PySide6 Desktop Messenger UI (with Network tab QR card)
└── tests/
    ├── test_tcp_chat.py        # TCP framing, routing, slow-consumer, security & DB tests
    └── test_web_gateway.py     # WebSocket <-> TCP gateway & reconnect catch-up tests
```

---

## 4. Quick Start (Join from Any Phone or Laptop)

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```
(`segno` is included in `requirements.txt` for terminal, web Invite, and desktop QR codes.)

### 2. Start Both the TCP Server and Web Gateway (Single Command)
```bash
python run_web.py --with-server
```
On startup, the terminal prints:
- Your real LAN IPv4 URLs (e.g., `http://192.168.1.15:8080`)
- A framed box with the join URL and a scannable QR code (or a friendly notice if no LAN IPv4 is active)
- The same QR code is available in the Web **Invite friends** dialog (`Copy link`) and the Desktop **Network** tab (`Join via QR`)
- The admin password file location (`data/.admin_password`, or pass `--admin-password <secret>`)

*(Alternatively, run them separately: `python run_server.py` in Terminal 1 and `python run_web.py` in Terminal 2.)*

### 3. Join from a Phone or Another Laptop (Same Wi-Fi)
1. Make sure all devices are on the **same Wi-Fi network**.
2. Open `http://<host-LAN-IP>:8080` in Chrome/Safari on the phone or laptop.
3. Enter a nickname and start chatting!
4. You can also launch `python run_client.py` (Desktop GUI) or `python run_cli_client.py --nickname CLIUser` (Terminal CLI) — everyone chats together in `# General`, custom rooms, and private DMs.

### 4. Access from Another Network (4G/5G Mobile Data or Different Wi-Fi)
Pass `--public` to `run_web.py` to create a free HTTPS/WSS **Cloudflare Quick Tunnel** (no account or router port-forwarding required):
```bash
python run_web.py --with-server --public
```
Within a few seconds, the terminal prints a public URL like `https://random-words.trycloudflare.com`. Share that link with anyone on 4G/5G or another Wi-Fi network — their browser connects over `wss://` to your gateway, which bridges 1:1 to your raw TCP server (`:55555`). Press `Ctrl+C` to close the tunnel.

### Firewall Setup
If phones on the same Wi-Fi cannot reach `http://<LAN-IP>:8080`, allow port `8080` (and `55555` for desktop clients):
- **Windows (PowerShell as Administrator)**:
  ```powershell
  New-NetFirewallRule -DisplayName "TCP Messenger Web" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
  New-NetFirewallRule -DisplayName "TCP Messenger Core" -Direction Inbound -Protocol TCP -LocalPort 55555 -Action Allow
  ```
- **Linux (`ufw`)**:
  ```bash
  sudo ufw allow 8080/tcp
  sudo ufw allow 55555/tcp
  ```

---

## 5. Wireshark Verification (`tcp.port == 55555`)

Even when users chat from phones over the Web Gateway, **Gateway ↔ Server** and **Desktop/CLI ↔ Server** traffic remains raw TCP on port `55555`:
1. Open **Wireshark** on the host running `tcp_server.py` and capture on **Adapter for loopback traffic capture** (or your Wi-Fi interface if the gateway runs on another machine).
2. Set display filter:
   ```text
   tcp.port == 55555
   ```
3. Observe the TCP 3-way handshake (`SYN` → `SYN, ACK` → `ACK`), 4-byte length-prefixed JSON payloads, `PING`/`PONG` frames, and `FIN, ACK` teardown.

---

## 6. Security Notes

- **Admin Password & Rate-Limit Isolation**: Never hardcoded or printed in plain text at startup (`data/.admin_password`), verified with constant-time `hmac.compare_digest`. Failed-login throttling (`5` attempts / `60s`) applies **only** to `is_admin=True` attempts keyed by `(client_ip, nickname)` so normal users are never locked out.
- **Nickname Claims (`resume_token`)**: First login of a nickname issues a random `resume_token` (stored hashed in SQLite `nick_claims`, 30-day TTL). Reconnecting or reclaiming an offline nickname requires the matching token, preventing DM history takeover and enabling silent ghost-session takeover on flaky Wi-Fi.
- **Stored-XSS Prevention on Uploads**: Server detects real MIME type via Pillow / magic bytes (ignoring client-supplied MIME). `/api/files/*` serves `inline` **only** for `image/png`, `image/jpeg`, `image/gif`, `image/webp`; everything else (including SVG and HTML) is forced `attachment` with `Content-Security-Policy: default-src 'none'; sandbox` and `X-Content-Type-Options: nosniff`.
- **Cross-Site WebSocket Hijacking & IP Privacy**: `/ws` rejects upgrades whose `Origin` header does not match `Host` (403). User IPs in `PRESENCE` / `AUTH_OK` are sent only to admins.
- **Input & Resource Limits**: Reserved nicknames blocked; whitespace collapsed (`"Ali  Khan"` == `"Ali Khan"`); 4,000-char text cap; `JOIN_ROOM` validates names without auto-creating; `REACT` verifies DM participant membership; per-client bounded outbound byte/frame queues + `select` send deadline; `--retention-days` cleans up old/orphaned uploads.
- **IP Bans (`--ban-ip`)**: Disabled by default (`check_ip_bans=False`) for shared NAT/Wi-Fi; enable only when clients have distinct IPs.
- **Optional Protocol Fields**: `resume_token`, `client_ip`, `offline_queued`, `before_rowid`, `client_id`, `reply_to`, `since`, `ts`, `iso_ts`.

---

## 7. Run Automated Tests

```bash
python -m unittest discover -s tests -v
```

---

## 8. UI Polish Screenshots (Before & After)

### Desktop (1280×800)
| Before (Light) | After (Light) |
| --- | --- |
| ![Before Desktop Light](docs/screenshots/before_desktop_light.png) | ![After Desktop Light](docs/screenshots/after_desktop_light.png) |

| Before (Dark) | After (Dark) |
| --- | --- |
| ![Before Desktop Dark](docs/screenshots/before_desktop_dark.png) | ![After Desktop Dark](docs/screenshots/after_desktop_dark.png) |

### Phone (375×812)
| Before (Light) | After (Light) |
| --- | --- |
| ![Before Phone Light](docs/screenshots/before_phone_light.png) | ![After Phone Light](docs/screenshots/after_phone_light.png) |

| Before (Dark) | After (Dark) |
| --- | --- |
| ![Before Phone Dark](docs/screenshots/before_phone_dark.png) | ![After Phone Dark](docs/screenshots/after_phone_dark.png) |

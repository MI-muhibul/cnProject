"""Shared configuration constants for TCP Messenger."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
BANS_FILE = DATA_DIR / "bans.json"
DB_FILE = DATA_DIR / "chat.db"
UPLOADS_DIR = DATA_DIR / "uploads"
ADMIN_SECRET_FILE = DATA_DIR / ".admin_password"
CLIENT_PREFS_FILE = DATA_DIR / "client_prefs.json"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_BIND_HOST = "0.0.0.0"
DEFAULT_PORT = 55555

DEFAULT_HTTP_HOST = "0.0.0.0"
DEFAULT_HTTP_PORT = 8080

# Used only when explicitly passed via env or CLI; run_server generates a secret otherwise
ENV_ADMIN_PASSWORD = os.environ.get("TCPCHAT_ADMIN_PASSWORD", "")

DEFAULT_ROOMS = ["General", "Study Group", "CN Lab"]

MAX_FRAME_SIZE = 8 * 1024 * 1024        # 8 MB max TCP frame
MAX_FILE_SIZE = 200 * 1024 * 1024       # 200 MB max chunked attachment
FILE_CHUNK_SIZE = 256 * 1024            # 256 KB raw chunk (~342 KB base64 JSON frame)
MAX_CONCURRENT_UPLOADS_PER_USER = 2
UPLOAD_IDLE_TIMEOUT_SEC = 60.0
MAX_AUTH_HISTORY_BYTES = 2 * 1024 * 1024  # Cap AUTH_OK frame well below MAX_FRAME_SIZE
MAX_THUMBNAIL_BYTES = 32 * 1024         # 32 KB max inline image thumbnail in history
MAX_HISTORY_PER_ROOM = 100
MAX_ROOMS = 50
MAX_MESSAGE_LENGTH = 4000
MAX_NICKNAME_LENGTH = 24
MAX_ROOM_NAME_LENGTH = 24

CLIENT_SEND_QUEUE_SIZE = 128
CLIENT_SEND_QUEUE_MAX_BYTES = 12 * 1024 * 1024  # 12 MB outbound buffer cap per client (fits 1 max FILE_DATA)
CLIENT_SEND_TIMEOUT = 5.0
DEFAULT_IDLE_TIMEOUT = 45.0

NICK_CLAIM_TTL_DAYS = 30
TRUSTED_GATEWAYS = {"127.0.0.1", "::1"}
INLINE_IMAGE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp"}

RATE_LIMIT_BURST = 25
RATE_LIMIT_REFILL_PER_SEC = 10.0
AUTH_FAIL_MAX_ATTEMPTS = 5
AUTH_FAIL_WINDOW_SEC = 60.0

RESERVED_NICKNAMES = {"system", "server", "root"}
ADMIN_ONLY_NICKNAMES = {"admin", "administrator", "moderator"}

AVATAR_COLORS = [
    "#0084FF",
    "#00B2FF",
    "#7C3AED",
    "#EC4899",
    "#F59E0B",
    "#10B981",
    "#EF4444",
    "#06B6D4",
]

QUICK_REACTIONS = ["❤️", "😂", "👍", "😮", "🔥"]

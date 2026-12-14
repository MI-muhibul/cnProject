"""Entry point for running the interoperable terminal CLI client."""

import argparse

from client.cli_client import CLIChatClient
from shared.config import DEFAULT_HOST, DEFAULT_PORT


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the TCP Messenger terminal CLI client."
    )
    parser.add_argument("--host", default=None, help=f"Server host (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=None, help=f"Server port (default: {DEFAULT_PORT})")
    parser.add_argument("--nickname", default=None, help="Nickname for login")
    parser.add_argument("--admin", action="store_true", help="Authenticate as Admin")
    parser.add_argument("--password", default=None, help="Admin password")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    CLIChatClient().run(
        host=args.host,
        port=args.port,
        nickname=args.nickname,
        is_admin=args.admin,
        password=args.password,
    )


if __name__ == "__main__":
    main()

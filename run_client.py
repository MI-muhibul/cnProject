"""Entry point for running the PySide6 Cosmos-styled TCP Messenger Desktop GUI."""

import argparse
import sys

from PySide6.QtWidgets import QApplication

from client.ui.chat_window import MessengerApp
from shared.config import DEFAULT_HOST, DEFAULT_PORT


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Launch the TCP Messenger PySide6 Desktop GUI client."
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Default server host in login form (default: {DEFAULT_HOST})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Default server port in login form (default: {DEFAULT_PORT})",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MessengerApp(default_host=args.host, default_port=args.port)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

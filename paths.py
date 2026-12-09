"""Shared paths for the local ChatGPT archive."""
import os, pathlib

BASE = pathlib.Path(os.environ.get("CHATGPT_ARCHIVE_DIR",
                                   pathlib.Path.home() / ".local/share/chatgpt-archive"))
RAW = BASE / "raw"
DB = BASE / "chatgpt.db"
TOKEN = BASE / "token.txt"
IDX = BASE / "conversations_index.json"
PORT = int(os.environ.get("CHATGPT_ARCHIVE_PORT", "8765"))
# 127.0.0.1 = this Mac only | 0.0.0.0 = any device on the local network
HOST = os.environ.get("CHATGPT_ARCHIVE_HOST", "0.0.0.0")

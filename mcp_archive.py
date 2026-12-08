#!/usr/bin/env python3
"""ChatGPT Explorer MCP server over stdio (newline-delimited JSON-RPC).

Usage:
    python3 mcp_archive.py                          # every account
    python3 mcp_archive.py --accounts <id>[,<id>]   # only these accounts
    MCP_ACCOUNTS=<id>,<id> python3 mcp_archive.py   # same, via env

All the work lives in mcp_core.py, which opens SQLite with mode=ro and
PRAGMA query_only. Nothing here talks to the chatgpt.com API.
"""
import json
import os
import sys

import mcp_core


def scope_from_argv():
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a in ("--accounts", "--account", "--conta") and i + 1 < len(args):
            return args[i + 1]
        for prefix in ("--accounts=", "--account=", "--conta="):
            if a.startswith(prefix):
                return a.split("=", 1)[1]
    return os.environ.get("MCP_ACCOUNTS") or os.environ.get("MCP_CONTA") or ""


def main():
    raw = scope_from_argv()
    scope = [s.strip() for s in raw.split(",") if s.strip()] or None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        batch = msg if isinstance(msg, list) else [msg]
        for m in batch:
            if not isinstance(m, dict):
                continue
            reply = mcp_core.handle(m, scope)
            if reply is not None:
                sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass

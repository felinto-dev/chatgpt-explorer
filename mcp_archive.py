#!/usr/bin/env python3
"""Servidor MCP do ChatGPT Explorer por stdio (JSON-RPC delimitado por linha).

Uso:
    python3 mcp_archive.py                 # todas as contas
    python3 mcp_archive.py --conta <id>    # preso a uma conta
    MCP_CONTA=<id> python3 mcp_archive.py  # idem, por variável de ambiente

Todo o trabalho fica em mcp_core.py, que abre o SQLite em mode=ro com
PRAGMA query_only. Nada aqui fala com a API do chatgpt.com.
"""
import json
import os
import sys

import mcp_core


def escopo_do_argv():
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a in ("--conta", "--account") and i + 1 < len(args):
            return args[i + 1].strip()
        if a.startswith("--conta=") or a.startswith("--account="):
            return a.split("=", 1)[1].strip()
    return (os.environ.get("MCP_CONTA") or os.environ.get("MCP_ACCOUNT") or "").strip()


def main():
    escopo = escopo_do_argv() or None
    for linha in sys.stdin:
        linha = linha.strip()
        if not linha:
            continue
        try:
            msg = json.loads(linha)
        except Exception:
            continue
        lote = msg if isinstance(msg, list) else [msg]
        for m in lote:
            if not isinstance(m, dict):
                continue
            resposta = mcp_core.tratar(m, escopo)
            if resposta is not None:
                sys.stdout.write(json.dumps(resposta, ensure_ascii=False) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass

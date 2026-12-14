#!/usr/bin/env python3
"""Deletion bookkeeping for archived conversations.

The sync never deletes a local payload: if a conversation disappears from the
account listing it is kept, and only flagged here. The flag lives in its own
table so `build_index.py --rebuild` (which drops `conv`) cannot lose it.
"""
import sqlite3
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
DB = BASE / "chatgpt.db"


def _connect(rw=False):
    con = sqlite3.connect(DB) if rw else sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def ensure():
    """Returns a writable connection with the table created when missing."""
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS conv_state(
        conv_id TEXT PRIMARY KEY,
        deleted_at TEXT,
        seen_at TEXT)""")
    con.commit()
    return con


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sync_marks(account_id, listed_ids):
    """Compares what the server lists now with what we knew for this account.

    - conversation that was listed before and is gone now  -> deleted_at = now
    - conversation flagged as deleted that shows up again   -> flag cleared
    Returns (novas_exclusoes, restauradas).
    """
    if not DB.exists():
        return 0, 0
    con = ensure()
    try:
        atuais = set(listed_ids)
        marcadas = {r["conv_id"] for r in con.execute(
            "SELECT cs.conv_id FROM conv_state cs JOIN conv c ON c.id = cs.conv_id "
            "WHERE cs.deleted_at IS NOT NULL AND COALESCE(c.account,'') = ?", (account_id,))}
        # Only conversations we had already seen in a listing can be declared gone.
        vistas = {r["conv_id"] for r in con.execute(
            "SELECT cs.conv_id FROM conv_state cs JOIN conv c ON c.id = cs.conv_id "
            "WHERE cs.seen_at IS NOT NULL AND COALESCE(c.account,'') = ?", (account_id,))}
        sumidas = vistas - atuais
        voltaram = marcadas & atuais
        quando = _now()
        for cid in sumidas:
            con.execute("UPDATE conv_state SET deleted_at = ? WHERE conv_id = ?", (quando, cid))
        for cid in voltaram:
            con.execute("UPDATE conv_state SET deleted_at = NULL WHERE conv_id = ?", (cid,))
        for cid in atuais:
            con.execute("INSERT INTO conv_state(conv_id, seen_at) VALUES(?, ?) "
                        "ON CONFLICT(conv_id) DO UPDATE SET seen_at = excluded.seen_at",
                        (cid, quando))
        con.commit()
        return len(sumidas), len(voltaram)
    finally:
        con.close()


def mark(conv_id, when=None):
    con = ensure()
    con.execute("INSERT INTO conv_state(conv_id, deleted_at) VALUES(?, ?) "
                "ON CONFLICT(conv_id) DO UPDATE SET deleted_at = excluded.deleted_at",
                (conv_id, when or _now()))
    con.commit()
    con.close()


def restore(conv_id):
    con = ensure()
    con.execute("UPDATE conv_state SET deleted_at = NULL WHERE conv_id = ?", (conv_id,))
    con.commit()
    con.close()


def map_deleted(account_id=""):
    """{conv_id: deleted_at} for the account (or every account)."""
    if not DB.exists():
        return {}
    try:
        con = _connect()
        cond = "WHERE cs.deleted_at IS NOT NULL"
        args = ()
        if account_id:
            cond += " AND COALESCE(c.account,'') = ?"
            args = (account_id,)
        out = {r["conv_id"]: r["deleted_at"] for r in con.execute(
            "SELECT cs.conv_id, cs.deleted_at FROM conv_state cs JOIN conv c ON c.id = cs.conv_id "
            + cond, args)}
        con.close()
        return out
    except sqlite3.Error:
        return {}


def deleted_at(conv_id):
    if not DB.exists():
        return None
    try:
        con = _connect()
        r = con.execute("SELECT deleted_at FROM conv_state WHERE conv_id = ?",
                        (conv_id,)).fetchone()
        con.close()
        return r["deleted_at"] if r else None
    except sqlite3.Error:
        return None

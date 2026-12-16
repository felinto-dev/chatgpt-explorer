#!/usr/bin/env python3
"""Alternative branches: regenerated/edited answers live in the raw payload,
outside the path to `current_node`. Here they are extracted into their own table
so the interface can switch between versions.

Usage: python3 branches.py [account]
"""
import json
import pathlib
import sqlite3
import sys

from build_index import msg_text, thread, ts

BASE = pathlib.Path(__file__).resolve().parent
DB = BASE / "chatgpt.db"
RAW = BASE / "raw"


def garantir(c):
    c.execute("""CREATE TABLE IF NOT EXISTS branch(
        conv_id TEXT, anchor_idx INTEGER, version INTEGER, n_versions INTEGER,
        node_id TEXT, role TEXT, ts TEXT, text TEXT, active INTEGER)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_branch_conv ON branch(conv_id, anchor_idx)")


def grupos(payload):
    """[{anchor_idx, versions:[{node, role, ts, text, active}]}] of a conversation."""
    mapping = payload.get("mapping") or {}
    chain = thread(payload)
    if not chain:
        return []
    out = []
    for idx, node in enumerate(chain):
        parent = node.get("parent")
        if not parent or parent not in mapping:
            continue
        kids = mapping[parent].get("children") or []
        if len(kids) < 2:
            continue
        meus = node.get("id") or None
        vers = []
        for nid in kids:
            n = mapping.get(nid) or {}
            msg = n.get("message") or {}
            txt = msg_text(msg) or ""
            if not txt.strip():
                continue
            vers.append({"node": nid, "role": (msg.get("author") or {}).get("role") or "",
                         "ts": ts(msg.get("create_time")) or "", "text": txt[:20000],
                         "active": bool(meus and nid == meus)})
        if len(vers) < 2:
            continue
        if not any(v["active"] for v in vers):     # nó fora do caminho? não deveria
            continue
        vers.sort(key=lambda v: v["ts"] or "")
        out.append({"anchor_idx": idx, "versions": vers})
    return out


def varrer(account=None, db=DB, progresso=True):
    con = sqlite3.connect(db, timeout=30)
    try:
        garantir(con)
        if account:
            con.execute("DELETE FROM branch WHERE conv_id IN "
                        "(SELECT id FROM conv WHERE COALESCE(account,'') = ?)", (account,))
        else:
            con.execute("DELETE FROM branch")
        convs = [(r[0], r[1]) for r in con.execute(
            "SELECT id, COALESCE(account,'') FROM conv" +
            (" WHERE COALESCE(account,'') = ?" if account else ""),
            ([account] if account else []))]
        lote, n_conv, n_ramos = [], 0, 0
        for i, (cid, acc) in enumerate(convs, 1):
            p = RAW / acc / f"{cid}.json"
            if not p.exists():
                continue
            try:
                payload = json.loads(p.read_text())
            except Exception:
                continue
            gs = grupos(payload)
            if not gs:
                continue
            n_conv += 1
            for g in gs:
                n_ramos += 1
                for k, v in enumerate(g["versions"]):
                    lote.append((cid, g["anchor_idx"], k, len(g["versions"]), v["node"],
                                 v["role"], v["ts"], v["text"], 1 if v["active"] else 0))
            if len(lote) > 3000:
                con.executemany("INSERT INTO branch VALUES(?,?,?,?,?,?,?,?,?)", lote)
                lote = []
            if progresso and i % 300 == 0:
                print(f"  {i}/{len(convs)}", flush=True)
        if lote:
            con.executemany("INSERT INTO branch VALUES(?,?,?,?,?,?,?,?,?)", lote)
        con.commit()
        tot = con.execute("SELECT COUNT(*) FROM branch" +
                          (" WHERE conv_id IN (SELECT id FROM conv WHERE COALESCE(account,'')=?)"
                           if account else ""),
                          ([account] if account else [])).fetchone()[0]
        return {"conversas": n_conv, "ramos": n_ramos, "linhas": tot}
    finally:
        con.close()


def ler(conv_id, db=DB):
    """{anchor_idx: {"active":i, "n":N, "versions":[{role,ts,text}]}}"""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        out = {}
        for r in con.execute(
                "SELECT anchor_idx, version, n_versions, role, ts, text, active "
                "FROM branch WHERE conv_id=? ORDER BY anchor_idx, version", (conv_id,)):
            g = out.setdefault(r[0], {"active": 0, "n": r[2], "versions": []})
            g["versions"].append({"role": r[3], "ts": r[4], "text": r[5]})
            if r[6]:
                g["active"] = len(g["versions"]) - 1
        return out
    finally:
        con.close()


if __name__ == "__main__":
    acc = sys.argv[1] if len(sys.argv) > 1 else None
    r = varrer(acc)
    print(f"{r['conversas']} conversas com ramos · {r['ramos']} pontos · {r['linhas']} versões")

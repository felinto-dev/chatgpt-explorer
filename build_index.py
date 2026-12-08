#!/usr/bin/env python3
"""Build SQLite FTS5 index from raw ChatGPT conversation JSON."""
import json, sqlite3, pathlib, re, sys, datetime

def ts(v):
    """Normalize epoch-float or ISO string to ISO-8601 UTC."""
    if v in (None, "", 0):
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    try:
        return datetime.datetime.utcfromtimestamp(f).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OSError, ValueError, OverflowError):
        return str(v)

import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from paths import RAW, DB  # noqa: E402
from sanitize import sanitize  # noqa: E402

def part_text(p):
    if isinstance(p, str):
        return p
    if isinstance(p, dict):
        for k in ("text", "content", "result"):
            v = p.get(k)
            if isinstance(v, str):
                return v
    return ""

def msg_text(m):
    if not m:
        return ""
    c = m.get("content") or {}
    ct = c.get("content_type")
    parts = c.get("parts") or []
    if ct == "code":
        return (c.get("text") or "")
    if ct == "execution_output":
        return c.get("text") or ""
    out = []
    for p in parts:
        t = part_text(p)
        if t:
            out.append(t)
    if not out and isinstance(c.get("text"), str):
        out.append(c["text"])
    return "\n".join(out).strip()

def extra_of(m):
    """Metadados que valem render: ferramenta, fontes, raciocínio, busca."""
    if not m:
        return None
    a = m.get("author") or {}
    md = m.get("metadata") or {}
    c = m.get("content") or {}
    e = {}

    if c.get("content_type") in ("code", "execution_output"):
        e["code"] = True
    tool = a.get("name") if a.get("role") == "tool" else None
    if tool:
        e["tool"] = tool
    if a.get("role") == "tool" and m.get("recipient"):
        e["recipient"] = m.get("recipient")

    # raciocínio (modelos thinking)
    sums = [t.get("summary") for t in (c.get("thoughts") or [])
            if isinstance(t, dict) and t.get("summary")]
    if sums:
        e["thoughts"] = sums[:20]
    if c.get("content_type") == "reasoning_recap" and isinstance(c.get("content"), str):
        e["recap"] = c["content"]

    # fontes citadas (dedup por URL normalizada)
    refs, vistos = [], set()

    def _chave(u):
        u = (u or "").split("#")[0]
        u = re.sub(r"[?&](utm_[^&]+|hl|locale)=[^&]*", "", u)
        return u.rstrip("/?")

    def _dom(u):
        m2 = re.match(r"https?://([^/]+)", u or "")
        return (m2.group(1).replace("www.", "") if m2 else "")
    for r in (md.get("content_references") or []):
        t = r.get("type")
        if t == "grouped_webpages":
            for it in (r.get("items") or []):
                u = it.get("url")
                k = _chave(u)
                if not u or k in vistos:
                    continue
                vistos.add(k)
                refs.append({"t": (it.get("title") or u).strip(), "u": u,
                             "d": it.get("attribution") or _dom(u),
                             "s": (it.get("snippet") or "").strip()[:220]})
        elif t == "url" and r.get("url"):
            u = r["url"]
            k = _chave(u)
            if k not in vistos:
                vistos.add(k)
                refs.append({"t": (r.get("title") or _dom(u) or u).strip(), "u": u,
                             "d": _dom(u), "s": ""})
        elif t == "file" and r.get("id"):
            refs.append({"t": r.get("name") or r["id"], "f": r["id"], "d": "arquivo", "s": ""})
    if refs:
        e["refs"] = refs[:40]

    # resultados de busca (web.run)
    grupos = md.get("search_result_groups") or []
    if grupos:
        res, n = [], 0
        for g in grupos[:12]:
            ents = g.get("entries") or []
            n += len(ents)
            res.append({"d": g.get("domain") or "", "n": len(ents),
                        "e": [{"t": (x.get("title") or "")[:120], "u": x.get("url")}
                              for x in ents[:4]]})
        e["results"] = res
        e["n_results"] = n

    return e or None


def thread(d):
    mapping = d.get("mapping") or {}
    cur = d.get("current_node")
    if cur not in mapping:
        # fall back: pick node with no children
        kids = {k for v in mapping.values() for k in (v.get("children") or [])}
        cands = [k for k in mapping if k not in kids]
        cur = cands[0] if cands else None
    chain = []
    seen = set()
    while cur and cur in mapping and cur not in seen:
        seen.add(cur)
        chain.append(mapping[cur])
        cur = mapping[cur].get("parent")
    chain.reverse()
    return chain

def main():
    rebuild = "--rebuild" in sys.argv
    if rebuild and DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS conv(
      id TEXT PRIMARY KEY, title TEXT, create_time TEXT, update_time TEXT,
      model TEXT, n_msg INTEGER, n_user INTEGER, chars INTEGER, archived INTEGER,
      gizmo TEXT, account TEXT);
    CREATE TABLE IF NOT EXISTS msg(
      id INTEGER PRIMARY KEY, conv_id TEXT, idx INTEGER, role TEXT,
      ts TEXT, text TEXT, extra TEXT);
    CREATE VIRTUAL TABLE IF NOT EXISTS msg_fts USING fts5(
      text, conv_id UNINDEXED, msg_id UNINDEXED, tokenize="unicode61 remove_diacritics 2");
    CREATE INDEX IF NOT EXISTS idx_msg_conv ON msg(conv_id, idx);
    """)
    done = {r[0] for r in con.execute("SELECT id FROM conv")}
    # raw/<conta>/<id>.json  (o formato antigo, raw/<id>.json, ainda é aceito)
    pares = []
    for p in sorted(RAW.glob("*.json")):
        pares.append(("", p))
    for d in sorted(x for x in RAW.iterdir() if x.is_dir()):
        for p in sorted(d.glob("*.json")):
            pares.append((d.name, p))
    files = [(acc, f) for acc, f in pares if f.stem not in done]
    n_conv = n_msg = 0
    for account, f in files:
        try:
            d = json.loads(f.read_text())
        except Exception as e:
            print("skip", f.name, e, file=sys.stderr)
            continue
        cid = d.get("conversation_id") or f.stem
        title = (d.get("title") or "(sem título)").strip()
        rows, nuser, chars = [], 0, 0
        for i, node in enumerate(thread(d)):
            m = node.get("message")
            if not m:
                continue
            role = (m.get("author") or {}).get("role") or "?"
            if role not in ("user", "assistant", "system", "tool"):
                continue
            t = msg_text(m)
            ex = extra_of(m)
            if not t and not ex:
                continue
            if role == "user":
                nuser += 1
            chars += len(t)
            rows.append((cid, i, role, ts(m.get("create_time")), t,
                         json.dumps(ex, ensure_ascii=False) if ex else None))
        cur = con.cursor()
        cur.execute("INSERT OR REPLACE INTO conv VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
            cid, title, ts(d.get("create_time")), ts(d.get("update_time")),
            d.get("default_model_slug") or "", len(rows), nuser, chars,
            1 if d.get("is_archived") else 0, d.get("gizmo_id") or "", account))
        for r in rows:
            cur.execute("INSERT INTO msg(conv_id,idx,role,ts,text,extra) "
                        "VALUES(?,?,?,?,?,?)", r)
            mid = cur.lastrowid
            cur.execute("INSERT INTO msg_fts(text,conv_id,msg_id) VALUES(?,?,?)",
                        (sanitize(r[4]), cid, mid))
        n_conv += 1
        n_msg += len(rows)
        if n_conv % 100 == 0:
            con.commit()
            print(f"{n_conv} convs / {n_msg} msgs", flush=True)
    con.commit()
    con.execute("INSERT INTO msg_fts(msg_fts) VALUES('optimize')")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("PRAGMA journal_mode=delete")
    con.commit()
    try:
        import os as _os
        _os.chmod(DB, 0o600)
    except Exception:
        pass
    print(f"INDEXED convs={n_conv} msgs={n_msg} db={DB.stat().st_size/1e6:.1f}MB")
    con.close()

if __name__ == "__main__":
    main()

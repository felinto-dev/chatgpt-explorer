#!/usr/bin/env python3
"""Local archive of the profile memories ("about you" summary + memory items).

Read-only against the account: two GETs (`/backend-api/memories` and the
summary checksum) plus, only when the source checksum changes, the generated
summary (`POST .../about_you/summary/stream` — a pure compute endpoint allowed
by net.open_post_read).

Every distinct version is stored in `chatgpt.db`, so the history survives a
revoked token: the UI keeps showing every past summary and every change to the
memory items with the date it was observed.
"""
import hashlib
import json
import sqlite3
import sys
import pathlib
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from paths import DB  # noqa: E402
import net  # noqa: E402

BASE_URL = "https://chatgpt.com/backend-api/memories"
SUMMARY_SOURCE = "personalization-setting"
SUMMARY_URL = BASE_URL + "/about_you/summary"
CHECKSUM_URL = SUMMARY_URL + "/checksum?source=" + SUMMARY_SOURCE
STREAM_URL = SUMMARY_URL + "/stream?source=" + SUMMARY_SOURCE


def _conn(rw=False):
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    if rw:
        c.execute("""CREATE TABLE IF NOT EXISTS memory_item (
            account TEXT NOT NULL,
            id TEXT NOT NULL,
            content TEXT NOT NULL,
            status TEXT,
            updated_at TEXT,
            conversation_id TEXT,
            created_ts REAL,
            first_seen INTEGER,
            last_seen INTEGER,
            removed_at INTEGER,
            content_hash TEXT,
            PRIMARY KEY (account, id))""")
        c.execute("""CREATE TABLE IF NOT EXISTS memory_item_hist (
            account TEXT NOT NULL,
            id TEXT NOT NULL,
            content TEXT NOT NULL,
            seen_at INTEGER NOT NULL,
            PRIMARY KEY (account, id, seen_at))""")
        c.execute("""CREATE TABLE IF NOT EXISTS memory_summary (
            account TEXT NOT NULL,
            checksum TEXT NOT NULL,
            generated_at TEXT,
            fetched_at INTEGER NOT NULL,
            sections TEXT NOT NULL,
            PRIMARY KEY (account, checksum))""")
        c.execute("""CREATE TABLE IF NOT EXISTS memory_sync (
            account TEXT PRIMARY KEY,
            checked_at INTEGER,
            ok INTEGER,
            error TEXT,
            items INTEGER)""")
        c.commit()
    return c


def _headers(token):
    return {
        "Authorization": "Bearer " + token,
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": "https://chatgpt.com/",
    }


def _sha(text):
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


def fetch_items(h, timeout=60):
    """GET /backend-api/memories — the individual memory items."""
    url = BASE_URL + "?limit=100"
    data = json.loads(net.get_bytes(url, h, timeout=timeout))
    items = data.get("memories") or []
    # defensive: follow a cursor if the API ever paginates
    while data.get("next_cursor") or data.get("cursor"):
        cur = data.get("next_cursor") or data.get("cursor")
        page = json.loads(net.get_bytes(url + "&cursor=" + str(cur), h, timeout=timeout))
        chunk = page.get("memories") or []
        if not chunk:
            break
        items += chunk
        data = page
    return items


def fetch_checksum(h, timeout=60):
    """Cheap change detector: source checksum + staleness of the cached summary."""
    return json.loads(net.get_bytes(CHECKSUM_URL, h, timeout=timeout))


def fetch_summary(h, timeout=180):
    """Streams the generated summary (SSE) and returns (checksum, generated_at, sections)."""
    body = b"{}"
    headers = dict(h)
    headers["Content-Type"] = "application/json"
    with net.open_post_read(STREAM_URL, headers, body=body, timeout=timeout) as r:
        raw = r.read()
    sections, checksum, generated = [], "", ""
    for block in raw.decode("utf-8", "replace").split("\n\n"):
        event, data = "", ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if not data:
            continue
        try:
            obj = json.loads(data)
        except ValueError:
            continue
        if event == "started":
            checksum = obj.get("sourceChecksum") or checksum
            generated = obj.get("generatedAtIso") or generated
        elif event == "section":
            sec = obj.get("section") or {}
            if sec.get("id") or sec.get("description"):
                sections.append({"id": sec.get("id") or "", "title": sec.get("title") or "",
                                 "description": sec.get("description") or ""})
    return checksum, generated, sections


def _record_sync(account, ok, error="", items=None):
    c = _conn(True)
    try:
        c.execute("""INSERT INTO memory_sync (account, checked_at, ok, error, items)
                     VALUES (?,?,?,?,?)
                     ON CONFLICT(account) DO UPDATE SET
                       checked_at=excluded.checked_at, ok=excluded.ok,
                       error=excluded.error, items=COALESCE(excluded.items, memory_sync.items)""",
                  (account, int(time.time()), 1 if ok else 0, error or "", items))
        c.commit()
    finally:
        c.close()


def _store_items(account, items):
    """Upserts the current snapshot and appends history rows when content changes."""
    now = int(time.time())
    c = _conn(True)
    try:
        before = {r["id"]: r for r in c.execute(
            "SELECT id, content_hash, removed_at, content FROM memory_item WHERE account=?", (account,))}
        seen = set()
        for it in items:
            mid = it.get("id") or _sha(it.get("content") or "")
            if not mid:
                continue
            seen.add(mid)
            text = it.get("content") or ""
            h = _sha(text)
            row = before.get(mid)
            if row is None:
                c.execute("""INSERT INTO memory_item
                    (account, id, content, status, updated_at, conversation_id, created_ts,
                     first_seen, last_seen, removed_at, content_hash)
                    VALUES (?,?,?,?,?,?,?,?,?,NULL,?)""",
                          (account, mid, text, it.get("status"), it.get("updated_at"),
                           it.get("conversation_id"), it.get("created_timestamp"), now, now, h))
                c.execute("""INSERT OR IGNORE INTO memory_item_hist (account, id, content, seen_at)
                             VALUES (?,?,?,?)""", (account, mid, text, now))
            else:
                mudou = row["content_hash"] != h
                voltou = row["removed_at"] is not None
                c.execute("""UPDATE memory_item SET content=?, status=?, updated_at=?,
                             conversation_id=?, created_ts=?, last_seen=?, removed_at=NULL,
                             content_hash=? WHERE account=? AND id=?""",
                          (text, it.get("status"), it.get("updated_at"), it.get("conversation_id"),
                           it.get("created_timestamp"), now, h, account, mid))
                if mudou or voltou:
                    c.execute("""INSERT OR REPLACE INTO memory_item_hist (account, id, content, seen_at)
                                 VALUES (?,?,?,?)""", (account, mid, text, now))
        for mid, row in before.items():
            if mid not in seen and row["removed_at"] is None:
                c.execute("UPDATE memory_item SET removed_at=? WHERE account=? AND id=?",
                          (now, account, mid))
        c.commit()
    finally:
        c.close()


def _store_summary(account, checksum, generated, sections):
    if not sections:
        return
    c = _conn(True)
    try:
        c.execute("""INSERT OR IGNORE INTO memory_summary
                     (account, checksum, generated_at, fetched_at, sections) VALUES (?,?,?,?,?)""",
                  (account, checksum or _sha(json.dumps(sections, ensure_ascii=False, sort_keys=True)),
                   generated, int(time.time()),
                   json.dumps(sections, ensure_ascii=False)))
        c.commit()
    finally:
        c.close()


def sync(account_id, headers, force=False, timeout=120):
    """One memory snapshot. Never raises for the caller to decide; returns dict."""
    try:
        items = fetch_items(headers, timeout=timeout)
        _store_items(account_id, items)

        ck = {}
        try:
            ck = fetch_checksum(headers, timeout=timeout)
        except Exception:
            ck = {}
        source = ck.get("sourceChecksum") or ""
        c = _conn()
        try:
            known = {r[0] for r in c.execute(
                "SELECT checksum FROM memory_summary WHERE account=?", (account_id,))}
        finally:
            c.close()
        # regenerate only when the source changed (or we have no summary yet)
        if source and (force or source not in known):
            checksum, generated, sections = fetch_summary(headers, timeout=max(timeout, 180))
            _store_summary(account_id, checksum or source, generated, sections)
        elif not known:
            checksum, generated, sections = fetch_summary(headers, timeout=max(timeout, 180))
            _store_summary(account_id, checksum or source, generated, sections)
        _record_sync(account_id, True, "", len(items))
        return {"ok": True, "items": len(items)}
    except Exception as e:
        _record_sync(account_id, False, f"{type(e).__name__}: {e}")
        raise


def _sections_diff(old_sections, new_sections):
    """Ids/titles whose text changed between two consecutive summary versions."""
    old = {s.get("id"): s for s in (old_sections or [])}
    new = {s.get("id"): s for s in (new_sections or [])}
    out = []
    for sid, s in new.items():
        o = old.get(sid)
        if o is None:
            out.append({"id": sid, "title": s.get("title") or "", "kind": "added"})
        elif (o.get("description") or "") != (s.get("description") or "") or \
                (o.get("title") or "") != (s.get("title") or ""):
            out.append({"id": sid, "title": s.get("title") or "", "kind": "changed"})
    for sid, o in old.items():
        if sid not in new:
            out.append({"id": sid, "title": o.get("title") or "", "kind": "removed"})
    return out


def snapshot(account_id):
    """Everything the UI needs: current summary, versions, items, timeline."""
    c = _conn()
    try:
        vers = [dict(r) for r in c.execute(
            """SELECT checksum, generated_at, fetched_at, sections FROM memory_summary
               WHERE account=? ORDER BY fetched_at DESC, checksum DESC""", (account_id,))]
        items = [dict(r) for r in c.execute(
            """SELECT id, content, status, updated_at, conversation_id, created_ts,
                      first_seen, last_seen, removed_at FROM memory_item
               WHERE account=? ORDER BY (removed_at IS NOT NULL), COALESCE(created_ts, first_seen) DESC""",
            (account_id,))]
        hist = [dict(r) for r in c.execute(
            """SELECT id, content, seen_at FROM memory_item_hist
               WHERE account=? ORDER BY seen_at ASC""", (account_id,))]
        st = c.execute("SELECT * FROM memory_sync WHERE account=?", (account_id,)).fetchone()
    finally:
        c.close()

    for v in vers:
        try:
            v["sections"] = json.loads(v["sections"])
        except ValueError:
            v["sections"] = []

    versions = []
    for i, v in enumerate(vers):
        older = vers[i + 1]["sections"] if i + 1 < len(vers) else []
        versions.append({
            "checksum": v["checksum"],
            "generated_at": v.get("generated_at") or "",
            "fetched_at": v.get("fetched_at"),
            "n_sections": len(v["sections"]),
            "changes": _sections_diff(older, v["sections"]),
        })

    # timeline: first observation of each item, later edits, removals, summary versions
    events = []
    first_seen, last_hash = {}, {}
    for h in hist:
        mid = h["id"]
        if mid not in first_seen:
            first_seen[mid] = h["seen_at"]
            last_hash[mid] = h["content"]
            events.append({"ts": h["seen_at"], "kind": "added", "id": mid, "text": h["content"]})
        elif last_hash.get(mid) != h["content"]:
            events.append({"ts": h["seen_at"], "kind": "changed", "id": mid, "text": h["content"],
                           "prev": last_hash.get(mid, "")})
            last_hash[mid] = h["content"]
    for it in items:
        if it.get("removed_at"):
            events.append({"ts": it["removed_at"], "kind": "removed", "id": it["id"],
                           "text": it["content"]})
    for v, meta in zip(vers, versions):
        events.append({"ts": v["fetched_at"], "kind": "summary", "id": v["checksum"],
                       "text": "", "changes": meta["changes"]})
    events.sort(key=lambda e: e.get("ts") or 0, reverse=True)

    return {
        "account": account_id,
        "summary": {
            "checksum": vers[0]["checksum"], "generated_at": vers[0].get("generated_at") or "",
            "fetched_at": vers[0]["fetched_at"], "sections": vers[0]["sections"],
        } if vers else None,
        "versions": versions,
        "items": items,
        "events": events,
        "last_sync": dict(st) if st else None,
    }


def version(account_id, checksum):
    """One stored summary version plus what changed against the previous one."""
    snap = snapshot(account_id)
    for i, v in enumerate(snap["versions"]):
        if v["checksum"] == checksum:
            c = _conn()
            try:
                row = c.execute("""SELECT sections FROM memory_summary
                                   WHERE account=? AND checksum=?""", (account_id, checksum)).fetchone()
            finally:
                c.close()
            newer = snap["versions"][i - 1]["changes"] if i > 0 else []
            return {"checksum": checksum, "generated_at": v["generated_at"],
                    "fetched_at": v["fetched_at"], "sections": json.loads(row[0]) if row else [],
                    "changes": v["changes"], "newer_changes": newer,
                    "is_current": bool(snap["summary"] and snap["summary"]["checksum"] == checksum)}
    return None


def sync_all(accounts_module, log=None):
    """Runs one memory snapshot for every account with a valid token."""
    out = {}
    for acc in accounts_module.list_accounts():
        aid = acc["id"]
        if acc.get("expired"):
            out[aid] = {"ok": False, "error": "token expirado"}
            continue
        tok = accounts_module.get_token(aid)
        if not tok:
            out[aid] = {"ok": False, "error": "sem token"}
            continue
        try:
            out[aid] = sync(aid, _headers(tok))
            if log:
                log(f"[{aid[:8]}] memórias: {out[aid]['items']} itens")
        except Exception as e:
            out[aid] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            if log:
                log(f"[{aid[:8]}] memórias falhou: {type(e).__name__}: {e}")
    return out


if __name__ == "__main__":
    import accounts as accounts_module
    def _log(*a):
        print(time.strftime("%Y-%m-%d %H:%M:%S"), *a)
    if len(sys.argv) > 1 and sys.argv[1] == "show":
        aid = sys.argv[2] if len(sys.argv) > 2 else accounts_module.list_accounts()[0]["id"]
        s = snapshot(aid)
        print(json.dumps({"summary": s["summary"] and {"checksum": s["summary"]["checksum"],
                                                        "generated_at": s["summary"]["generated_at"],
                                                        "sections": len(s["summary"]["sections"])},
                          "items": len(s["items"]), "versions": len(s["versions"]),
                          "events": len(s["events"])}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(sync_all(accounts_module, _log), ensure_ascii=False, indent=2))

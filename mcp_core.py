#!/usr/bin/env python3
"""Core of the ChatGPT Explorer MCP server — read-only tools.

An instance runs with a scope: `None` means every account, otherwise a list of
account ids. Every query is filtered by that scope, and per-conversation tools
check ownership before returning anything.

The database is opened with `mode=ro` and `PRAGMA query_only`, so a write fails
at the SQLite level. Nothing here talks to the chatgpt.com API.
"""
import json
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DB = BASE / "chatgpt.db"
TEXT_LIMIT = 40000
PROTOCOL = "2025-06-18"


def db():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    return con


def scope_list(scope):
    """Normalise the scope: None (everything) or a list of account ids."""
    if scope is None:
        return None
    if isinstance(scope, str):
        scope = [scope]
    ids = [str(s).strip() for s in scope if str(s).strip()]
    return ids or None


def account_filter(scope, column="account"):
    """Returns (sql, args) for `column IN (...)`, or ("", ()) when unrestricted."""
    ids = scope_list(scope)
    if not ids:
        return "", ()
    marks = ",".join("?" * len(ids))
    return f"{column} IN ({marks})", tuple(ids)


def fts_query(text):
    words = [w for w in re.findall(r"[\wÀ-ÿ]{2,}",
                                   unicodedata.normalize("NFC", text or ""))]
    if not words:
        return ""
    return " ".join(f'"{w}"*' for w in words[:8])


def clean(txt):
    return (txt or "").replace("\x01", "«").replace("\x02", "»").strip()


def cut(txt, limit=TEXT_LIMIT):
    txt = txt or ""
    if len(txt) <= limit:
        return txt, False
    return txt[:limit] + "\n\n… (truncated)", True


def owner(cid):
    con = db()
    try:
        r = con.execute("SELECT account FROM conv WHERE id = ?", (cid,)).fetchone()
        return r["account"] if r else None
    finally:
        con.close()


def allowed(cid, scope):
    acc = owner(cid)
    if acc is None:
        return False, f"conversation {cid} not found"
    ids = scope_list(scope)
    if ids and acc not in ids:
        return False, "this conversation belongs to an account outside this scope"
    return True, ""


def accounts_summary():
    con = db()
    try:
        return [dict(r) for r in con.execute(
            "SELECT account, COUNT(*) AS conversations, MIN(create_time) AS first, "
            "MAX(update_time) AS last FROM conv GROUP BY account ORDER BY 2 DESC")]
    finally:
        con.close()


# ------------------------------------------------------------------ tools
def t_archive_stats(args, scope):
    cond, arg = account_filter(scope)
    where = f"WHERE {cond}" if cond else ""
    con = db()
    try:
        total = con.execute(f"SELECT COUNT(*) c, SUM(n_msg) m FROM conv {where}", arg).fetchone()
        period = con.execute(
            f"SELECT MIN(create_time) a, MAX(update_time) b FROM conv {where}", arg).fetchone()
        pii = con.execute(
            f"SELECT COUNT(*) c, COUNT(DISTINCT conv_id) v FROM pii {where}", arg).fetchone()
        if cond:
            branches = con.execute(
                "SELECT COUNT(DISTINCT b.conv_id) c FROM branch b JOIN conv cv ON cv.id = b.conv_id "
                f"WHERE {cond.replace('account', 'cv.account')}", arg).fetchone()["c"]
        else:
            branches = con.execute("SELECT COUNT(DISTINCT conv_id) c FROM branch").fetchone()["c"]
    finally:
        con.close()

    ids = scope_list(scope)
    projects = attachments = 0
    for p in sorted(BASE.glob("projects-*.json")):
        acc = p.stem.replace("projects-", "")
        if ids and acc not in ids:
            continue
        try:
            projects += len(json.loads(p.read_text()).get("items") or [])
        except Exception:
            pass
    for p in sorted(BASE.glob("files-manifest-*.json")):
        acc = p.stem.replace("files-manifest-", "")
        if ids and acc not in ids:
            continue
        try:
            attachments += sum(1 for e in json.loads(p.read_text()).values() if e.get("local"))
        except Exception:
            pass

    out = {"conversations": total["c"], "messages": total["m"],
           "period": {"from": period["a"], "to": period["b"]},
           "projects": projects, "attachments_downloaded": attachments,
           "sensitive_data": {"findings": pii["c"], "conversations": pii["v"]},
           "conversations_with_versions": branches}
    out["accounts"] = [a for a in accounts_summary() if not ids or a["account"] in ids]
    out["scope"] = "all accounts" if not ids else ids
    return out


def t_search(args, scope):
    q = (args.get("query") or "").strip()
    if not q:
        return {"error": "missing 'query'"}
    limit = min(int(args.get("limit") or 10), 50)
    fq = fts_query(q)
    if not fq:
        return {"items": [], "total": 0}
    cond, arg = account_filter(scope, "c.account")
    if not cond:
        extra = (args.get("account") or "").strip()
        if extra:
            cond, arg = "c.account = ?", (extra,)
    extra_sql = f" AND {cond}" if cond else ""
    con = db()
    try:
        rows = con.execute(f"""
            SELECT c.id, c.title, c.account, c.create_time, c.update_time, c.n_msg,
                   COUNT(*) AS hits, MIN(msg_fts.msg_id) AS message_id
            FROM msg_fts JOIN conv c ON c.id = msg_fts.conv_id
            WHERE msg_fts MATCH ?{extra_sql}
            GROUP BY c.id ORDER BY hits DESC, c.update_time DESC LIMIT ?""",
            (fq, *arg, limit)).fetchall()
        items = []
        for r in rows:
            snip = con.execute("""
                SELECT snippet(msg_fts, 0, char(1), char(2), ' … ', 24) s
                FROM msg_fts WHERE msg_fts MATCH ? AND conv_id = ? LIMIT 1""",
                (fq, r["id"])).fetchone()
            try:
                del_row = con.execute("SELECT deleted_at FROM conv_state WHERE conv_id = ?",
                                      (r["id"],)).fetchone()
            except sqlite3.Error:
                del_row = None
            items.append({"id": r["id"], "title": r["title"], "account": r["account"],
                          "updated": r["update_time"], "messages": r["n_msg"],
                          "matches": r["hits"], "message_id": r["message_id"],
                          "deleted": bool(del_row and del_row["deleted_at"]),
                          "snippet": clean(snip["s"] if snip else "")})
        return {"total": len(items), "items": items}
    finally:
        con.close()


def t_list(args, scope):
    limit = min(int(args.get("limit") or 20), 100)
    offset = max(int(args.get("offset") or 0), 0)
    order = {"recent": "update_time DESC", "oldest": "create_time ASC",
             "newest": "create_time DESC"}.get(args.get("order") or "recent",
                                               "update_time DESC")
    cond, arg = account_filter(scope)
    parts, args_sql = ([cond], list(arg)) if cond else ([], [])
    if (args.get("project") or "").strip():
        parts.append("gizmo = ?"); args_sql.append(args["project"].strip())
    if not cond:
        extra = (args.get("account") or "").strip()
        if extra:
            parts.append("account = ?"); args_sql.append(extra)
    where = ("WHERE " + " AND ".join(parts)) if parts else ""
    con = db()
    try:
        try:
            con.execute("SELECT 1 FROM conv_state LIMIT 1")
            tem_estado = True
        except sqlite3.Error:
            tem_estado = False
        if tem_estado and args.get("deleted_only"):
            parts.append("cs.deleted_at IS NOT NULL")
            where = ("WHERE " + " AND ".join(parts)) if parts else ""
        juncao = " LEFT JOIN conv_state cs ON cs.conv_id = cv.id" if tem_estado else ""
        col_del = "cs.deleted_at" if tem_estado else "NULL AS deleted_at"
        total = con.execute(
            f"SELECT COUNT(*) c FROM conv cv{juncao} {where}", args_sql).fetchone()["c"]
        rows = con.execute(
            f"SELECT cv.id, cv.title, cv.account, cv.create_time, cv.update_time, cv.n_msg, "
            f"cv.n_user, cv.gizmo, {col_del} FROM conv cv{juncao} {where} "
            f"ORDER BY cv.{order} LIMIT ? OFFSET ?", (*args_sql, limit, offset)).fetchall()
        itens = []
        for r in rows:
            d = dict(r)
            d["deleted"] = bool(d.pop("deleted_at", None))
            itens.append(d)
        return {"total": total, "items": itens}
    finally:
        con.close()


def t_read(args, scope):
    cid = (args.get("id") or "").strip()
    if not cid:
        return {"error": "missing 'id' (get one from search_conversations or list_conversations)"}
    ok, msg = allowed(cid, scope)
    if not ok:
        return {"error": msg}
    limit = max(int(args.get("max_chars") or 20000), 1000)
    with_tools = bool(args.get("include_tools"))
    con = db()
    try:
        cv = con.execute("SELECT * FROM conv WHERE id = ?", (cid,)).fetchone()
        rows = con.execute(
            "SELECT idx, role, ts, text FROM msg WHERE conv_id = ? ORDER BY idx",
            (cid,)).fetchall()
    finally:
        con.close()
    msgs, used, truncated = [], 0, False
    for r in rows:
        if r["role"] in ("tool", "system") and not with_tools:
            continue
        text = r["text"] or ""
        if used + len(text) > limit:
            text = text[: max(limit - used, 0)] + "\n… (truncated)"
            truncated = True
        used += len(text)
        msgs.append({"idx": r["idx"], "role": r["role"], "at": r["ts"], "text": text})
        if truncated:
            break
    d = dict(cv)
    return {"id": d.get("id"), "title": d.get("title"), "account": d.get("account"),
            "created": d.get("create_time"), "updated": d.get("update_time"),
            "model": d.get("model"), "project": d.get("gizmo"),
            "messages": msgs, "truncated": truncated,
            "local_url": f"http://127.0.0.1:8765/#/c/{cid}"}


def t_projects(args, scope):
    ids = scope_list(scope)
    if not ids and (args.get("account") or "").strip():
        ids = [args["account"].strip()]
    out = []
    for p in sorted(BASE.glob("projects-*.json")):
        acc = p.stem.replace("projects-", "")
        if ids and acc not in ids:
            continue
        try:
            data = json.loads(p.read_text())
        except Exception:
            continue
        for it in (data.get("items") or []):
            out.append({"id": it.get("id"), "name": it.get("name") or it.get("title"),
                        "account": acc, "files": len(it.get("files") or [])})
    out.sort(key=lambda x: (x["name"] or "").lower())
    return {"total": len(out), "projects": out}


def t_project(args, scope):
    pid = (args.get("id") or "").strip()
    ids = scope_list(scope)
    if not ids and (args.get("account") or "").strip():
        ids = [args["account"].strip()]
    found = None
    for p in sorted(BASE.glob("projects-*.json")):
        acc = p.stem.replace("projects-", "")
        if ids and acc not in ids:
            continue
        try:
            for it in (json.loads(p.read_text()).get("items") or []):
                if it.get("id") == pid:
                    found = (acc, it); break
        except Exception:
            continue
        if found:
            break
    if not found:
        return {"error": f"project {pid} not found"}
    acc, it = found
    con = db()
    try:
        convs = [dict(r) for r in con.execute(
            "SELECT id, title, create_time, update_time, n_msg FROM conv "
            "WHERE gizmo = ? ORDER BY update_time DESC LIMIT 200", (pid,))]
    finally:
        con.close()
    files = [{"name": f.get("name") or f.get("file_name") or f.get("id"),
              "size": f.get("size")} for f in (it.get("files") or [])]
    return {"id": pid, "name": it.get("name") or it.get("title"), "account": acc,
            "conversations": convs, "files": files}


def t_sensitive(args, scope):
    kind = (args.get("kind") or "").strip()
    limit = min(int(args.get("limit") or 20), 100)
    cond, arg = account_filter(scope)
    parts, args_sql = ([cond], list(arg)) if cond else ([], [])
    if not cond and (args.get("account") or "").strip():
        parts.append("account = ?"); args_sql.append(args["account"].strip())
    if kind:
        parts.append("kind = ?"); args_sql.append(kind)
    where = ("WHERE " + " AND ".join(parts)) if parts else ""
    con = db()
    try:
        if args.get("group_by_value"):
            rows = con.execute(
                f"SELECT kind, value, COUNT(DISTINCT conv_id) conversations, COUNT(*) findings "
                f"FROM pii {where} GROUP BY kind, value ORDER BY conversations DESC LIMIT ?",
                (*args_sql, limit)).fetchall()
            return {"items": [dict(r) for r in rows]}
        rows = con.execute(
            f"SELECT kind, COUNT(*) findings, COUNT(DISTINCT conv_id) conversations "
            f"FROM pii {where} GROUP BY kind ORDER BY findings DESC", args_sql).fetchall()
        return {"kinds": [dict(r) for r in rows],
                "tip": "pass group_by_value=true to see which values repeat across conversations"}
    finally:
        con.close()


def t_export(args, scope):
    cid = (args.get("id") or "").strip()
    if not cid:
        return {"error": "missing 'id'"}
    ok, msg = allowed(cid, scope)
    if not ok:
        return {"error": msg}
    import export as ex
    name, raw = ex.conv_md_bytes(cid, owner(cid))
    if not raw:
        return {"error": "conversation not found"}
    text, truncated = cut(raw.decode("utf-8", "replace"))
    con = db()
    try:
        title = con.execute("SELECT title FROM conv WHERE id = ?", (cid,)).fetchone()["title"]
    finally:
        con.close()
    return {"id": cid, "title": title, "filename": name, "truncated": truncated,
            "markdown": text}


def t_attachments(args, scope):
    cid = (args.get("id") or "").strip()
    if not cid:
        return {"error": "missing 'id'"}
    ok, msg = allowed(cid, scope)
    if not ok:
        return {"error": msg}
    import files as fm
    acc = owner(cid)
    items = []
    for e in fm.conv_files(acc, cid):
        items.append({"name": e.get("name"), "mime": e.get("mime"),
                      "downloaded": bool(e.get("available")),
                      "unavailable": bool(e.get("gone")),
                      "path": str(fm.local_file(acc, e["file_id"]) or "")})
    return {"total": len(items), "attachments": items}


TOOLS = [
    ("archive_stats",
     "Overview of the archive: conversations, messages, period, projects, attachments and "
     "sensitive-data findings. Start here to learn what exists before searching.",
     {"type": "object", "properties": {}}, t_archive_stats),
    ("search_conversations",
     "Full-text search across every message (SQLite FTS5, accent-insensitive, prefix match). "
     "Returns conversations with a highlighted snippet delimited by « ».",
     {"type": "object",
      "properties": {"query": {"type": "string", "description": "term or phrase"},
                     "account": {"type": "string",
                                 "description": "narrow to one account (ignored when the server is scoped)"},
                     "limit": {"type": "integer", "description": "max conversations (default 10)"}},
      "required": ["query"]}, t_search),
    ("list_conversations",
     "List conversations by date, optionally filtered by project.",
     {"type": "object",
      "properties": {"account": {"type": "string"}, "project": {"type": "string"},
                     "order": {"type": "string", "enum": ["recent", "oldest", "newest"]},
                     "deleted_only": {"type": "boolean",
                                      "description": "only conversations deleted on ChatGPT (kept in the archive)"},
                     "limit": {"type": "integer"}, "offset": {"type": "integer"}}}, t_list),
    ("read_conversation",
     "Read a whole conversation (roles, timestamps, text). Use after search_conversations.",
     {"type": "object",
      "properties": {"id": {"type": "string"},
                     "include_tools": {"type": "boolean",
                                       "description": "include tool and system messages"},
                     "max_chars": {"type": "integer", "description": "default 20000"}},
      "required": ["id"]}, t_read),
    ("list_projects",
     "List ChatGPT projects (folders) with id, name and number of files.",
     {"type": "object", "properties": {"account": {"type": "string"}}}, t_projects),
    ("read_project",
     "Details of one project: its conversations and attached files.",
     {"type": "object", "properties": {"id": {"type": "string"}, "account": {"type": "string"}},
      "required": ["id"]}, t_project),
    ("sensitive_data",
     "CPF/CNPJ, e-mail, phone, postal code, password and card numbers found in the archive, "
     "grouped by kind or by repeated value.",
     {"type": "object",
      "properties": {"kind": {"type": "string", "enum": ["cpf", "cnpj", "email", "telefone",
                                                        "cep", "senha", "cartao"]},
                     "account": {"type": "string"},
                     "group_by_value": {"type": "boolean",
                                        "description": "true = one row per value, with how many conversations cite it"},
                     "limit": {"type": "integer"}}}, t_sensitive),
    ("export_markdown",
     "Return the conversation as Markdown (frontmatter, date separators, sources) to cite or archive.",
     {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}, t_export),
    ("list_attachments",
     "Attachments of a conversation, with the local path when already downloaded.",
     {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}, t_attachments),
]


def call(name, args, scope=None):
    for n, _d, _s, fn in TOOLS:
        if n == name:
            try:
                return fn(args or {}, scope)
            except Exception as e:
                return {"error": f"{type(e).__name__}: {e}"}
    return {"error": f"unknown tool: {name}"}


def tool_list():
    return [{"name": n, "description": d, "inputSchema": s} for n, d, s, _ in TOOLS]


def handle(msg, scope=None):
    """Handle one JSON-RPC message and return the response (or None)."""
    method = msg.get("method")
    i = msg.get("id")
    params = msg.get("params") or {}
    ids = scope_list(scope)

    if method == "initialize":
        name = "chatgpt-explorer"
        if ids:
            name += " (" + ", ".join(c[:8] for c in ids) + ")"
        info = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": name, "version": "2.0.0"},
                "instructions": "Local, READ-ONLY archive of the user's ChatGPT history. "
                                "There is no tool that creates, edits, deletes or sends anything."}
        if ids:
            info["instructions"] += " This instance only sees: " + ", ".join(ids) + "."
        return {"jsonrpc": "2.0", "id": i, "result": info}
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": i, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": i, "result": {"tools": tool_list()}}
    if method == "tools/call":
        out = call(params.get("name"), params.get("arguments") or {}, scope)
        failed = isinstance(out, dict) and out.get("error")
        return {"jsonrpc": "2.0", "id": i,
                "result": {"content": [{"type": "text",
                                        "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                           "isError": bool(failed)}}
    if method in ("resources/list", "prompts/list"):
        key = "resources" if method.startswith("resources") else "prompts"
        return {"jsonrpc": "2.0", "id": i, "result": {key: []}}
    if i is None:
        return None
    return {"jsonrpc": "2.0", "id": i,
            "error": {"code": -32601, "message": f"unsupported method: {method}"}}

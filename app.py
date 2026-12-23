#!/usr/bin/env python3
"""Local read-only web UI for archived ChatGPT conversations."""
import hmac
import json, sqlite3, pathlib, re, time, secrets, hashlib, hmac, mimetypes, urllib.parse, urllib.request, urllib.error, http.server, socketserver, subprocess, sys, datetime, os

import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from paths import DB, PORT, HOST  # noqa: E402
import net  # noqa: E402
HERE = pathlib.Path(__file__).resolve().parent


def conn():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def fts_query(q):
    toks = re.findall(r"\w+", q, flags=re.UNICODE)
    if not toks:
        return None
    parts = []
    for i, t in enumerate(toks):
        if i == len(toks) - 1 and len(t) >= 3:
            parts.append(f'"{t}"*')
        else:
            parts.append(f'"{t}"')
    return " AND ".join(parts)


def api_list(params):
    q = (params.get("q") or "").strip()
    project = (params.get("project") or "").strip()
    account = (params.get("account") or "").strip()
    # "" = everything, "only" = deleted conversations, "hide" = skip them
    deleted = (params.get("deleted") or "").strip().lower()
    import convstate
    dmap = convstate.map_deleted(account)
    limit = min(int(params.get("limit") or 60), 300)
    offset = max(int(params.get("offset") or 0), 0)
    sort = params.get("sort") or "updated"
    # field + direction; "created" kept for compatibility
    ORDERS = {
        "updated": ("update_time", "DESC"),
        "created": ("create_time", "DESC"),
        "oldest": ("create_time", "ASC"),
    }
    col, dirn = ORDERS.get(sort, ORDERS["updated"])
    c = conn()
    if q:
        fq = fts_query(q)
        if not fq:
            return {"items": [], "total": 0, "query": q}
        # relevance by default; date when the user picks a sort order
        outer = "score" if sort == "updated" else f"cv.{col} {dirn}"
        # the search honours the selected account
        acc_cond = " AND COALESCE(cv.account,'') = ?" if account else ""
        acc_args = (account,) if account else ()
        rows = c.execute(f"""
            SELECT conv_id, score, snip, hits, hit_msg FROM (
              SELECT conv_id, msg_id AS hit_msg, score, snip,
                     COUNT(*) OVER (PARTITION BY conv_id) AS hits,
                     ROW_NUMBER() OVER (PARTITION BY conv_id ORDER BY score) AS rn
              FROM (
                SELECT conv_id, msg_id, bm25(msg_fts) AS score,
                       snippet(msg_fts, 0, char(1), char(2), ' … ', 30) AS snip
                FROM msg_fts WHERE msg_fts MATCH ?
              )
            ) t JOIN conv cv ON cv.id = t.conv_id
            WHERE rn = 1{acc_cond} ORDER BY {outer}, cv.id LIMIT ? OFFSET ?""",
            (fq, *acc_args, limit, offset)).fetchall()
        ids = [r["conv_id"] for r in rows]
        if not ids:
            return {"items": [], "total": 0, "query": q}
        ph = ",".join("?" * len(ids))
        meta = {r["id"]: r for r in c.execute(
            f"SELECT id,title,create_time,update_time,n_msg,n_user,chars FROM conv WHERE id IN ({ph})", ids)}
        items = []
        for r in rows:
            m = meta.get(r["conv_id"])
            if not m:
                continue
            foi = bool(dmap.get(m["id"]))
            if (deleted == "only" and not foi) or (deleted == "hide" and foi):
                continue
            items.append({"id": m["id"], "title": m["title"], "create": m["create_time"],
                          "update": m["update_time"], "n_msg": m["n_msg"], "n_user": m["n_user"],
                          "snippet": r["snip"], "hits": r["hits"],
                          "hit_msg": r["hit_msg"], "deleted": foi})
        total = c.execute(
            "SELECT COUNT(DISTINCT m.conv_id) FROM msg_fts m JOIN conv cv ON cv.id = m.conv_id "
            "WHERE m.msg_fts MATCH ?" + (" AND COALESCE(cv.account,'') = ?" if account else ""),
            (fq, *acc_args)).fetchone()[0]
        if deleted:
            total = len(items)
        return {"items": items, "total": total, "query": q}
    cond, args = [], []
    if project:
        cond.append("cv.gizmo = ?"); args.append(project)
    if account:
        cond.append("COALESCE(cv.account,'') = ?"); args.append(account)
    # conv_state is created lazily by the sync; treat a missing table as "nothing deleted"
    tem_estado = True
    try:
        c.execute("SELECT 1 FROM conv_state LIMIT 1")
    except Exception:
        tem_estado = False
    if tem_estado and deleted == "only":
        cond.append("cs.deleted_at IS NOT NULL")
    elif tem_estado and deleted == "hide":
        cond.append("cs.deleted_at IS NULL")
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    juncao = " LEFT JOIN conv_state cs ON cs.conv_id = cv.id" if tem_estado else ""
    col_del = "cs.deleted_at" if tem_estado else "NULL"
    rows = c.execute(
        f"SELECT cv.id, cv.title, cv.create_time, cv.update_time, cv.n_msg, cv.n_user, "
        f"cv.chars, cv.account, {col_del} AS deleted_at FROM conv cv{juncao} {where} "
        f"ORDER BY cv.{col} {dirn}, cv.id LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    total = c.execute(f"SELECT COUNT(*) FROM conv cv{juncao} {where}", args).fetchone()[0]
    return {"items": [dict(r) | {"create": r["create_time"], "update": r["update_time"],
                                 "snippet": "", "hits": 0,
                                 "deleted": bool(r["deleted_at"])} for r in rows],
            "total": total, "query": ""}


PII_ROTULOS = {"cpf": "CPF", "cnpj": "CNPJ", "email": "e-mail", "telefone": "telefone",
               "cartao": "cartão", "cep": "CEP", "jwt": "token JWT",
               "chave": "chave de API", "senha": "senha"}


def api_pii_summary(params):
    account = (params.get("account") or "").strip()
    c = conn()
    try:
        where, args = "", []
        if account:
            where, args = " WHERE account = ?", [account]
        kinds = [{"kind": r["kind"], "rotulo": PII_ROTULOS.get(r["kind"], r["kind"]),
                  "n": r["n"]}
                 for r in c.execute(f"SELECT kind, COUNT(*) n FROM pii{where} "
                                    f"GROUP BY kind ORDER BY n DESC", args)]
        total = sum(k["n"] for k in kinds)
        convs = c.execute(f"SELECT COUNT(DISTINCT conv_id) FROM pii{where}", args).fetchone()[0]
        return {"total": total, "conversas": convs, "kinds": kinds, "account": account}
    finally:
        c.close()


def api_pii_items(params):
    account = (params.get("account") or "").strip()
    kind = (params.get("kind") or "").strip()
    limit = min(int(params.get("limit") or 100), 400)
    offset = max(int(params.get("offset") or 0), 0)
    cond, args = [], []
    if account:
        cond.append("p.account = ?"); args.append(account)
    if kind:
        cond.append("p.kind = ?"); args.append(kind)
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    c = conn()
    try:
        rows = c.execute(f"""
            SELECT p.kind, p.value, p.conv_id, p.msg_id, cv.title, cv.create_time,
                   m.role, m.ts, m.text
            FROM pii p JOIN conv cv ON cv.id = p.conv_id
            LEFT JOIN msg m ON m.id = p.msg_id
            {where} ORDER BY cv.update_time DESC, m.idx LIMIT ? OFFSET ?""",
            (*args, limit, offset)).fetchall()
        itens = []
        for r in rows:
            txt = (r["text"] or "").replace("\n", " ")
            txt = re.sub(r"\*\*|__|`", "", txt)          # markdown cru atrapalha o trecho
            txt = re.sub(r"\s*\|\s*\|\s*", " · ", txt)   # tabelas colapsadas em "| |"
            txt = re.sub(r"\s{2,}", " ", txt).strip()
            i = txt.find(r["value"])
            ini = max(0, i - 80) if i > 0 else 0
            fim = min(len(txt), ini + 200)
            exc = (("…" if ini else "") + txt[ini:fim] + ("…" if fim < len(txt) else ""))
            itens.append({"kind": r["kind"], "rotulo": PII_ROTULOS.get(r["kind"], r["kind"]),
                          "value": r["value"], "conv": r["conv_id"], "title": r["title"],
                          "create": r["create_time"], "role": r["role"], "ts": r["ts"],
                          "msg_id": r["msg_id"], "excerpt": exc.strip()})
        total = c.execute(f"SELECT COUNT(*) FROM pii p JOIN conv cv ON cv.id = p.conv_id {where}",
                          args).fetchone()[0]
        return {"items": itens, "total": total}
    finally:
        c.close()


def _norm_pii(kind, valor):
    """Comparison key: 111.444.777-35 and 11144477735 are the same CPF."""
    v = (valor or "").strip()
    if kind == "email":
        return v.lower()
    if kind == "senha":
        return v
    d = re.sub(r"\D", "", v)
    if kind == "telefone":
        if len(d) > 11 and d.startswith("55"):
            d = d[2:]
        d = d.lstrip("0") or d
    return d or v


def _pii_rows(account="", kind=""):
    cond, args = [], []
    if account:
        cond.append("p.account = ?"); args.append(account)
    if kind:
        cond.append("p.kind = ?"); args.append(kind)
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    c = conn()
    try:
        return c.execute(f"""
            SELECT p.kind, p.value, p.conv_id, p.msg_id, COALESCE(m.ts,'') AS ts
            FROM pii p LEFT JOIN msg m ON m.id = p.msg_id {where}""", args).fetchall()
    finally:
        c.close()


def api_pii_groups(params):
    """Groups by normalised value: the same CPF/phone across conversations becomes one row."""
    account = (params.get("account") or "").strip()
    kind = (params.get("kind") or "").strip()
    q = (params.get("q") or "").strip()
    limit = min(int(params.get("limit") or 200), 500)
    qn = re.sub(r"\W", "", q).lower()
    grupos = {}
    for r in _pii_rows(account, kind):
        chave = (r["kind"], _norm_pii(r["kind"], r["value"]))
        if q and q.lower() not in (r["value"] or "").lower() and not (qn and qn in chave[1].lower()):
            continue
        g = grupos.setdefault(chave, {"kind": r["kind"], "convs": set(), "hits": 0,
                                      "formas": {}, "last": "", "msg": None})
        g["convs"].add(r["conv_id"])
        g["hits"] += 1
        g["formas"][r["value"]] = g["formas"].get(r["value"], 0) + 1
        if r["ts"] > g["last"]:
            g["last"], g["msg"] = r["ts"], r["msg_id"]
    itens = []
    for (k, _), g in grupos.items():
        formas = sorted(g["formas"].items(), key=lambda x: -x[1])
        itens.append({"kind": k, "rotulo": PII_ROTULOS.get(k, k), "value": formas[0][0],
                      "formas": [f for f, _ in formas],
                      "n_conv": len(g["convs"]), "n_hits": g["hits"],
                      "last": g["last"], "msg_id": g["msg"]})
    itens.sort(key=lambda x: (-x["n_conv"], -x["n_hits"], x["value"]))
    return {"items": itens[:limit], "total": len(itens)}


def api_pii_group(params):
    """Every conversation citing a value (whatever the formatting)."""
    account = (params.get("account") or "").strip()
    kind = params.get("kind") or ""
    alvo = _norm_pii(kind, params.get("value") or "")
    por_conv = {}
    for r in _pii_rows(account, kind):
        if _norm_pii(r["kind"], r["value"]) != alvo:
            continue
        cv = por_conv.setdefault(r["conv_id"], {"hits": 0, "msg_id": r["msg_id"], "ts": r["ts"],
                                                "formas": set()})
        cv["hits"] += 1
        cv["formas"].add(r["value"])
        if r["ts"] and (not cv["ts"] or r["ts"] < cv["ts"]):
            cv["ts"], cv["msg_id"] = r["ts"], r["msg_id"]
    if not por_conv:
        return {"value": params.get("value"), "kind": kind, "convs": []}
    c = conn()
    try:
        ids = list(por_conv)
        marcas = ",".join("?" * len(ids))
        metadados = {r["id"]: r for r in c.execute(
            f"SELECT id, title, create_time, update_time FROM conv WHERE id IN ({marcas})", ids)}
    finally:
        c.close()
    convs = []
    for cid, cv in por_conv.items():
        meta = metadados.get(cid)
        convs.append({"id": cid,
                      "title": (meta["title"] if meta else "") or "",
                      "create": (meta["create_time"] if meta else "") or "",
                      "update": (meta["update_time"] if meta else "") or "",
                      "hits": cv["hits"], "msg_id": cv["msg_id"], "ts": cv["ts"],
                      "formas": sorted(cv["formas"])})
    convs.sort(key=lambda x: x["update"] or x["ts"], reverse=True)
    return {"value": params.get("value"), "kind": kind, "convs": convs}


def api_pii_conv(params):
    """Sensitive values of a conversation, for the highlight in the reader."""
    cid = params.get("id") or ""
    c = conn()
    try:
        rows = c.execute("SELECT kind, value FROM pii WHERE conv_id = ?", (cid,)).fetchall()
        return {"items": [{"kind": r["kind"], "value": r["value"]} for r in rows]}
    finally:
        c.close()


def api_conv(params):
    cid = params.get("id") or ""
    c = conn()
    cv = c.execute("SELECT * FROM conv WHERE id=?", (cid,)).fetchone()
    if not cv:
        return {"error": "not found"}
    msgs = []
    for r in c.execute("SELECT id,idx,role,ts,text,extra FROM msg WHERE conv_id=? ORDER BY idx", (cid,)):
        m = dict(r)
        raw = m.pop("extra", None)
        if raw:
            try:
                m["x"] = json.loads(raw)
            except Exception:
                pass
        msgs.append(m)
    import branches as br
    import convstate
    conversa = dict(cv)
    conversa["deleted_at"] = convstate.deleted_at(cid)
    return {"conversation": conversa, "messages": msgs, "branches": br.ler(cid)}


def api_files(params=None):
    """Attachments of a conversation (or a summary of the account)."""
    import files as fm
    p = params or {}
    account = (p.get("account") or "").strip()
    if not account:
        from accounts import first_account
        f = first_account()
        account = f["id"] if f else ""
    if not account:
        return {"files": [], "error": "sem conta"}
    if p.get("conv"):
        return {"files": fm.conv_files(account, p["conv"])}
    return {"stats": fm.stats(account), "pending": len(fm.missing(account))}


def api_files_stats(params=None):
    import files as fm
    p = params or {}
    account = (p.get("account") or "").strip()
    if not account:
        from accounts import first_account
        f = first_account()
        account = f["id"] if f else ""
    return fm.stats(account) if account else {"total": 0, "local": 0, "missing": 0}


def api_stats(params=None):
    account = ((params or {}).get("account") or "").strip()
    c = conn()
    where, args = "", []
    if account:
        where, args = "WHERE COALESCE(account,'') = ?", [account]
    r = c.execute(f"SELECT COUNT(*) n, SUM(n_msg) m, MIN(create_time) a, MAX(update_time) b, "
                  f"SUM(chars) ch FROM conv {where}", args).fetchone()
    return {"conversations": r["n"], "messages": r["m"], "first": (r["a"] or "")[:10],
            "last": (r["b"] or "")[:10], "chars": r["ch"], "account": account}


def _iso(epoch):
    try:
        return datetime.datetime.utcfromtimestamp(float(epoch)).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return ""


def _auth_headers(account_id=""):
    from accounts import get_token, first_account
    if not account_id:
        f = first_account()
        account_id = f["id"] if f else ""
    return {
        "Authorization": "Bearer " + get_token(account_id),
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": "https://chatgpt.com/",
    }


def api_online(params):
    """Search the whole account through the ChatGPT API. GET only."""
    q = (params.get("q") or "").strip()
    if not q:
        return {"items": [], "total": 0, "query": "", "source": "online"}
    acc_id = (params.get("account") or "").strip()
    url = "https://chatgpt.com/backend-api/conversations/search?" + urllib.parse.urlencode(
        {"query": q, "limit": 60})
    import net
    with net.open_get(url, _auth_headers(acc_id), timeout=40,
                      pool=_proxy_pool(acc_id)) as r:
        d = json.loads(r.read())
    c = conn()
    if acc_id:
        local = {row[0] for row in c.execute(
            "SELECT id FROM conv WHERE COALESCE(account,'')=?", (acc_id,))}
    else:
        local = {row[0] for row in c.execute("SELECT id FROM conv")}
    items = []
    for it in d.get("items") or []:
        cid = it.get("conversation_id")
        pl = it.get("payload") or {}
        items.append({
            "id": cid,
            "title": it.get("title") or "",
            "update": _iso(it.get("update_time")),
            "snippet": pl.get("snippet") or "",
            "kind": pl.get("kind") or "",
            "local": cid in local,
        })
    return {"items": items, "total": len(items), "query": q, "source": "online"}


def api_fetch(params):
    """Downloads a conversation that is not in the archive yet and reindexes it. GET only."""
    from paths import BASE
    import accounts as acc_mod
    acc_id = (params.get("account") or "").strip()
    if not acc_id:
        f = acc_mod.first_account()
        acc_id = f["id"] if f else ""
    rawdir = acc_mod.raw_dir(acc_id)
    cid = (params.get("id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", cid):
        return {"ok": False, "error": "id inválido"}
    out = rawdir / f"{cid}.json"
    if not out.exists():
        import time as _t
        url = f"https://chatgpt.com/backend-api/conversation/{cid}"
        body = None
        for attempt in range(3):
            try:
                with net.open_get(url, _auth_headers(acc_id), timeout=90,
                                  pool=_proxy_pool(acc_id)) as r:
                    body = r.read()
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 2:
                    _t.sleep(min(int(e.headers.get("retry-after") or 20) + 2, 45))
                    continue
                return {"ok": False, "error": f"HTTP {e.code}"}
        if body is None:
            return {"ok": False, "error": "sem resposta"}
        json.loads(body)
        tmp = rawdir / f"{cid}.tmp"
        tmp.write_bytes(body)
        tmp.rename(out)
        here = pathlib.Path(__file__).resolve().parent
        subprocess.run([sys.executable, str(here / "build_index.py")],
                       capture_output=True, timeout=600)
    return {"ok": True, "id": cid}


def api_projects(params):
    """Project list (ChatGPT Projects). GET on the sidebar; on-disk cache."""
    from paths import BASE
    import accounts as acc_mod
    acc_id = (params.get("account") or "").strip()
    if not acc_id:
        first = acc_mod.first_account()
        acc_id = first["id"] if first else ""
    token = acc_mod.get_token(acc_id) if acc_id else ""
    cache = BASE / f"projects-{acc_id}.json" if acc_id else BASE / "projects.json"
    ttl = int(params.get("ttl") or 300)
    fresh = cache.exists() and (time.time() - cache.stat().st_mtime) < ttl
    if fresh and not params.get("force"):
        data = json.loads(cache.read_text())
    else:
        items, cursor, guard = [], None, 0
        try:
            while True:
                p = {"limit": 50}
                if cursor:
                    p["cursor"] = cursor
                url = ("https://chatgpt.com/backend-api/gizmos/snorlax/sidebar?"
                       + urllib.parse.urlencode(p))
                with net.open_get(url, _auth_headers(acc_id), timeout=45,
                                  pool=_proxy_pool(acc_id)) as r:
                    d = json.loads(r.read())
                items += d.get("items") or []
                cursor = d.get("cursor")
                guard += 1
                if not cursor or guard > 10:
                    break
                time.sleep(0.5)
        except Exception as e:
            if cache.exists():
                data = json.loads(cache.read_text())
                data["stale"] = f"{type(e).__name__}"
                return data
            return {"items": [], "total": 0, "error": str(e)}

        out = []
        for it in items:
            g = it.get("gizmo") or {}
            disp = g.get("display") or {}
            out.append({
                "id": g.get("id"),
                "name": disp.get("name") or "",
                "created": g.get("created_at") or "",
                "updated": g.get("updated_at") or "",
                "interactions": g.get("num_interactions") or 0,
                "archived": bool(g.get("is_archived")),
                "files": [{"name": f.get("name") or f.get("file_name") or f.get("id"),
                           "size": f.get("size"), "id": f.get("id")}
                          for f in (it.get("files") or [])],
            })
        data = {"items": out, "total": len(out)}
        cache.write_text(json.dumps(data, ensure_ascii=False))

    # how many conversations of each project exist in the local archive
    c = conn()
    counts, spans = {}, {}
    for gid, n, lo, hi in c.execute(
            "SELECT gizmo, COUNT(*), MIN(create_time), MAX(update_time) FROM conv "
            "WHERE gizmo IS NOT NULL AND gizmo <> '' GROUP BY gizmo"):
        counts[gid] = n
        spans[gid] = (lo, hi)
    for p in data["items"]:
        p["local"] = counts.get(p["id"], 0)

    # projects that exist in the conversations but not in the sidebar (deleted/hidden)
    known = {p["id"] for p in data["items"]}
    for gid, n in counts.items():
        if gid in known:
            continue
        lo, hi = spans.get(gid, ("", ""))
        data["items"].append({
            "id": gid, "name": "(projeto removido)", "local": n, "orphan": True,
            "created": lo or "", "updated": hi or "", "interactions": n, "files": [],
            "archived": True,
        })
    data["items"].sort(key=lambda p: (p.get("orphan", False), p.get("created") or ""), reverse=False)
    data["total"] = len(data["items"])
    return data


def _mcp_keys_path():
    return ARCHIVE_BASE / "mcp_keys.json"


def _mcp_load():
    """MCP access keys: each one carries a scope (all accounts or a list)."""
    try:
        dados = json.loads(_mcp_keys_path().read_text())
    except Exception:
        dados = {}
    chaves = dados.get("keys")
    if isinstance(chaves, list):
        return chaves
    # migration from the old model (one token per account in mcp_tokens.json)
    antigas = {}
    try:
        antigas = json.loads((ARCHIVE_BASE / "mcp_tokens.json").read_text())
    except Exception:
        pass
    chaves = []
    for acc, tok in antigas.items():
        chaves.append({"id": secrets.token_hex(4), "label": f"conta {acc[:8]}",
                       "token": tok, "accounts": [acc], "created": int(time.time())})
    if chaves:
        chaves.append({"id": secrets.token_hex(4), "label": "todas as contas",
                       "token": secrets.token_urlsafe(24), "accounts": ["*"],
                       "created": int(time.time())})
        _mcp_save(chaves)
    return chaves


def _mcp_save(chaves):
    p = _mcp_keys_path()
    p.write_text(json.dumps({"keys": chaves}, indent=1))
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass


def _mcp_norm_scope(accounts):
    if not accounts or accounts == ["*"]:
        return ["*"]
    return [str(a).strip() for a in accounts if str(a).strip()]


def _mcp_new_key(label, accounts):
    chaves = _mcp_load()
    chave = {"id": secrets.token_hex(4), "label": (label or "").strip() or "chave",
             "token": secrets.token_urlsafe(24), "accounts": _mcp_norm_scope(accounts),
             "created": int(time.time())}
    chaves.append(chave)
    _mcp_save(chaves)
    return chave


def _mcp_resolve(ident):
    """Accepts a key id or an account id (compatibility). Returns the key."""
    chaves = _mcp_load()
    for c in chaves:
        if c.get("id") == ident:
            return c
    for c in chaves:
        if c.get("accounts") == [ident]:
            return c
    # /mcp/<account_id> requested for the first time: create that account's key
    try:
        import accounts as acc_mod
        if any(a["id"] == ident for a in acc_mod.list_accounts()):
            return _mcp_new_key(f"conta {ident[:8]}", [ident])
    except Exception:
        pass
    return None


def _mcp_ok(chave, header):
    alvo = (chave.get("token") or "").strip()
    tok = (header or "").strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    return bool(alvo) and bool(tok) and hmac.compare_digest(tok, alvo)


def _mcp_scope(chave):
    contas = chave.get("accounts") or ["*"]
    return None if contas == ["*"] or "*" in contas else contas


def _proxy_pool(account_id=""):
    """Proxy pool of an account (falls back to CHATGPT_EXPLORER_PROXY)."""
    import accounts as acc_mod
    import proxy as proxy_client
    texto = ""
    if account_id:
        try:
            texto = acc_mod.get_proxy(account_id)
        except Exception:
            texto = ""
    texto = texto or os.environ.get("CHATGPT_EXPLORER_PROXY", "")
    if not texto.strip():
        return None
    try:
        return proxy_client.Pool(proxy_client.parse_pool(texto))
    except ValueError:
        return None


def api_proxy_get(params=None):
    """Proxy list configured for one account (plus the environment default)."""
    import accounts as acc_mod
    import proxy as proxy_client
    acc = ((params or {}).get("account") or "").strip()
    if not acc:
        return {"error": "account required"}
    texto = acc_mod.get_proxy(acc)
    try:
        descrito = proxy_client.Pool(proxy_client.parse_pool(texto)).describe()
    except ValueError as e:
        descrito = []
        texto = texto or ""
    return {"account": acc, "proxy": texto, "parsed": descrito,
            "env_fallback": bool(os.environ.get("CHATGPT_EXPLORER_PROXY"))}


def api_proxy_save(params=None):
    """Stores the proxy list for an account (one per line; empty disables it)."""
    import accounts as acc_mod
    import proxy as proxy_client
    p = params or {}
    acc = (p.get("account") or "").strip()
    texto = (p.get("proxy") or "").strip()
    if not acc:
        return {"ok": False, "error": "account required"}
    try:
        proxy_client.parse_pool(texto)      # validate before saving
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    acc_mod.set_proxy(acc, texto)
    return {"ok": True, "parsed": proxy_client.Pool(
        proxy_client.parse_pool(texto)).describe()}


def api_proxy_test(params=None):
    """Tries a real GET against chatgpt.com through the proxy (read-only)."""
    import accounts as acc_mod
    import proxy as proxy_client
    p = params or {}
    acc = (p.get("account") or "").strip()
    texto = (p.get("proxy") or "").strip() or acc_mod.get_proxy(acc)
    if not texto:
        return {"ok": False, "error": "no proxy to test"}
    try:
        pool = proxy_client.Pool(proxy_client.parse_pool(texto))
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    t0 = time.time()
    try:
        with net.open_get("https://chatgpt.com/backend-api/me", _auth_headers(acc),
                          timeout=25, pool=pool) as r:
            corpo = r.read()
        return {"ok": True, "status": r.status, "ms": int((time.time() - t0) * 1000),
                "proxies": pool.describe(), "bytes": len(corpo)}
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": e.code, "error": f"HTTP {e.code}",
                "ms": int((time.time() - t0) * 1000), "proxies": pool.describe()}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "ms": int((time.time() - t0) * 1000)}


def _lan_ip():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def api_mcp_keys(params=None):
    """MCP keys with URL, token and scope — what the manage panel shows."""
    import accounts as acc_mod
    try:
        contas = {c["id"]: c.get("label") or c["id"] for c in acc_mod.list_accounts()}
    except Exception:
        contas = {}
    ip, porta = _lan_ip(), PORT
    saida = []
    for c in _mcp_load():
        escopo = c.get("accounts") or ["*"]
        url = f"http://{ip}:{porta}/mcp/{c['id']}"
        if escopo == ["*"]:
            rotulo_escopo, detalhe = "todas as contas", list(contas.values())
        else:
            rotulo_escopo = "1 conta" if len(escopo) == 1 else f"{len(escopo)} contas"
            detalhe = [contas.get(a, a[:8]) for a in escopo]
        saida.append({
            "id": c["id"], "label": c.get("label"), "accounts": escopo,
            "scope_label": rotulo_escopo, "scope_detail": detalhe,
            "url": url, "url_local": f"http://127.0.0.1:{porta}/mcp/{c['id']}",
            "token": c.get("token"), "created": c.get("created"),
            "snippet": json.dumps({"mcpServers": {"chatgpt-explorer": {
                "type": "http", "url": url,
                "headers": {"Authorization": "Bearer " + c["token"]}}}},
                indent=2, ensure_ascii=False),
        })
    return {"items": saida, "accounts": [{"id": k, "label": v} for k, v in contas.items()],
            "tools": 9, "read_only": True}


def api_mcp_key_create(params=None):
    p = params or {}
    contas = p.get("accounts")
    if p.get("all"):
        contas = ["*"]
    if not contas:
        return {"ok": False, "error": "escolha ao menos uma conta (ou todas)"}
    chave = _mcp_new_key(p.get("label"), contas)
    return {"ok": True, "id": chave["id"], "token": chave["token"]}


def api_mcp_key_rotate(params=None):
    ident = ((params or {}).get("id") or "").strip()
    chaves = _mcp_load()
    for c in chaves:
        if c.get("id") == ident:
            c["token"] = secrets.token_urlsafe(24)
            _mcp_save(chaves)
            return {"ok": True, "token": c["token"]}
    return {"ok": False, "error": "chave não encontrada"}


def api_mcp_key_delete(params=None):
    ident = ((params or {}).get("id") or "").strip()
    chaves = [c for c in _mcp_load() if c.get("id") != ident]
    _mcp_save(chaves)
    return {"ok": True}


def api_accounts(params=None):
    """Lists the accounts plus the sync state of each one."""
    import accounts as acc_mod
    st = {}
    try:
        st = json.loads((ARCHIVE_BASE / "sync_state.json").read_text()).get("accounts", {})
    except Exception:
        pass
    out = []
    for a in acc_mod.list_accounts():
        s = st.get(a["id"], {})
        a2 = dict(a)
        a2["sync_ok"] = s.get("ok", True)
        a2["reason"] = s.get("reason", "")
        a2["checked_at"] = s.get("checked_at")
        a2["conversations_local"] = s.get("conversations")
        # "running" only counts when the round started less than 15 min ago
        # (protects against a process dying mid-round and a stuck state)
        started = s.get("started_at") or 0
        a2["running"] = bool(s.get("running")) and (time.time() - started) < 900
        a2["done"] = s.get("done")
        a2["total"] = s.get("total")
        a2["rate"] = s.get("rate")
        a2["started_at"] = s.get("started_at")
        # total known from the server index, even before the first round
        try:
            idx = json.loads((ARCHIVE_BASE / f"index-{a['id']}.json").read_text())
            a2["index_total"] = len(idx)
        except Exception:
            a2["index_total"] = None
        out.append(a2)
    return {"items": out, "total": len(out)}


def api_status(params=None):
    """Sync state + token validity of the requested account."""
    from paths import BASE
    import accounts as acc_mod
    acc_id = ((params or {}).get("account") or "").strip()
    acc = acc_mod.get_account(acc_id) if acc_id else acc_mod.first_account()
    st = {}
    try:
        st = json.loads((BASE / "sync_state.json").read_text()).get("accounts", {})
    except Exception:
        pass
    s = st.get(acc["id"], {}) if acc else {}
    return {
        "account": acc["id"] if acc else "",
        "label": acc["label"] if acc else "",
        "sync_ok": s.get("ok", True),
        "reason": s.get("reason", ""),
        "checked_at": s.get("checked_at"),
        "token_exp": acc.get("exp", 0) if acc else 0,
        "days_left": acc.get("days_left") if acc else None,
        "hours_left": acc.get("hours_left") if acc else None,
        "minutes_left": acc.get("minutes_left") if acc else None,
        "conversations": s.get("conversations"),
    }


def _api_memories(params):
    aid = (params.get("account") or "").strip()
    if not aid:
        return {"error": "account missing"}
    import memories
    return memories.snapshot(aid)


def _api_memories_version(params):
    aid = (params.get("account") or "").strip()
    ck = (params.get("checksum") or "").strip()
    if not aid or not ck:
        return {"error": "parameters missing"}
    import memories
    v = memories.version(aid, ck)
    return v or {"error": "version not found"}


ROUTES = {"/api/accounts": api_accounts, "/api/mcp/keys": api_mcp_keys,
          "/api/account/proxy": api_proxy_get, "/api/status": api_status, "/api/list": api_list,
          "/api/conversation": api_conv, "/api/stats": api_stats,
          "/api/files": api_files, "/api/files/stats": api_files_stats,
          "/api/online": api_online, "/api/fetch": api_fetch, "/api/projects": api_projects,
          "/api/memories": lambda p: _api_memories(p), "/api/memories/version": _api_memories_version,
          "/api/touch": lambda params=None: {"ok": True}}


# ---------- password authentication ----------
from paths import BASE as ARCHIVE_BASE  # noqa: E402

AUTH_FILE = ARCHIVE_BASE / "auth.txt"


def _stored_hash():
    try:
        return AUTH_FILE.read_text().strip()
    except Exception:
        return ""


IDLE_TIMEOUT = int(os.environ.get("CHATGPT_ARCHIVE_IDLE", "300"))   # 5 min
SESSIONS = {}   # sid -> last use (epoch)


def _new_session():
    """Creates an in-memory session. Expired by server-side inactivity."""
    sid = secrets.token_hex(16)
    SESSIONS[sid] = time.time()
    return sid


def _valid_session(sid):
    if not sid:
        return False
    last = SESSIONS.get(sid)
    if last is None:
        return False
    if time.time() - last > IDLE_TIMEOUT:
        SESSIONS.pop(sid, None)
        return False
    SESSIONS[sid] = time.time()     # cada requisição renova o prazo
    return True


def _env_password():
    """Password from the environment (Docker/CapRover). Wins over the on-disk hash."""
    for nome in ("CHATGPT_EXPLORER_PASSWORD", "CHATGPT_ARCHIVE_PASSWORD"):
        valor = os.environ.get(nome)
        if valor:
            return valor
    return ""


def _check_password(pw):
    if not isinstance(pw, str) or not pw:
        return False
    do_ambiente = _env_password()
    if do_ambiente:
        return hmac.compare_digest(pw.encode(), do_ambiente.encode())
    stored = _stored_hash()
    if not stored:
        return False
    calc = hashlib.sha256(pw.encode()).hexdigest()
    return hmac.compare_digest(calc, stored)


PUBLIC = {"/api/login"}


class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        if self.path.endswith(('.html', '/')):
            self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    def _mcp(self, u):
        """MCP endpoint: /mcp/<key_id> (or the account id, for compatibility)."""
        import mcp_core
        ident = u.path[len("/mcp"):].strip("/").split("/")[0]
        if u.path.rstrip("/") == "/mcp" or not ident:
            return self._send_json({"error": "use /mcp/<chave> — a URL está no painel gerir"}, 404)
        chave = _mcp_resolve(ident)
        if not chave:
            return self._send_json({"error": "endpoint desconhecido"}, 404)
        if not _mcp_ok(chave, self.headers.get("Authorization") or ""):
            return self._send_json({"error": "token inválido para esta chave"}, 401)
        escopo = _mcp_scope(chave)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            corpo = self.rfile.read(n) if n else b""
            msg = json.loads(corpo or b"{}")
        except Exception:
            return self._send_json({"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32700, "message": "JSON inválido"}}, 400)
        lote = msg if isinstance(msg, list) else [msg]
        respostas = [r for r in (mcp_core.handle(m, escopo) for m in lote
                                 if isinstance(m, dict)) if r is not None]
        if not respostas:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        corpo_saida = json.dumps(respostas if isinstance(msg, list) else respostas[0],
                                 ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo_saida)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo_saida)

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path.startswith("/mcp"):
            return self._mcp(u)
        if u.path in ("/api/account/proxy/save", "/api/account/proxy/test"):
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                data = {}
            fn = api_proxy_save if u.path.endswith("/save") else api_proxy_test
            return self._send_json(fn(data))
        if u.path in ("/api/mcp/keys/create", "/api/mcp/keys/rotate", "/api/mcp/keys/delete"):
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                data = {}
            fn = {"/api/mcp/keys/create": api_mcp_key_create,
                  "/api/mcp/keys/rotate": api_mcp_key_rotate,
                  "/api/mcp/keys/delete": api_mcp_key_delete}[u.path]
            return self._send_json(fn(data))
        if u.path == "/api/accounts/renew":
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._send_json({"ok": False, "error": "payload inválido"}, 400)
            import accounts as acc_mod
            acc_id = (data.get("id") or "").strip()
            token = (data.get("token") or "").strip()
            try:
                info = acc_mod.decode_token(token)
                if not info.get("exp"):
                    raise ValueError("token sem campo exp — não parece um accessToken")
                if info["exp"] < time.time():
                    raise ValueError("esse token já expirou")
                with net.open_get("https://chatgpt.com/backend-api/me",
                                  {"Authorization": "Bearer " + token, "User-Agent": "Mozilla/5.0",
                                   "Accept": "*/*", "Referer": "https://chatgpt.com/"},
                                  timeout=30, pool=_proxy_pool(acc_id)) as r:
                    r.read()
                acc = acc_mod.renew_token(acc_id, token)
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)
            except Exception as e:
                return self._send_json({"ok": False, "error": f"token recusado ({type(e).__name__})"}, 400)
            # re-enable this account's sync on the next round
            try:
                st = json.loads((ARCHIVE_BASE / "sync_state.json").read_text())
                st.get("accounts", {}).pop(acc_id, None)
                (ARCHIVE_BASE / "sync_state.json").write_text(json.dumps(st))
            except Exception:
                pass
            return self._send_json({"ok": True, "account": acc})

        if u.path == "/api/files/fetch":
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._send_json({"ok": False, "error": "payload inválido"}, 400)
            import files as fm
            from accounts import first_account
            account = (data.get("account") or "").strip()
            if not account:
                f = first_account()
                account = f["id"] if f else ""
            ids = data.get("ids") or []
            if not ids and data.get("conv"):
                ids = [e["file_id"] for e in fm.conv_files(account, data["conv"])
                       if not e.get("available")]
            if not ids:
                ids = [e["file_id"] for e in fm.missing(account, int(data.get("limit") or 10))]
            ids = ids[:int(data.get("limit") or 20)]
            ok, falhas = 0, []
            for fid in ids:
                p, r2 = fm.download(account, fid)
                if p:
                    ok += 1
                else:
                    falhas.append({"id": fid, "erro": r2})
                    if "429" in str(r2) or "TooMany" in str(r2):
                        break
            return self._send_json({"ok": True, "baixados": ok, "falhas": falhas[:5],
                                    "stats": fm.stats(account)})

        if u.path == "/api/accounts/delete":
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._send_json({"ok": False, "error": "payload inválido"}, 400)
            import accounts as acc_mod
            acc_id = (data.get("id") or "").strip()
            if not acc_mod.get_account(acc_id):
                return self._send_json({"ok": False, "error": "conta não encontrada"}, 400)
            acc_mod.remove_account(acc_id, purge=bool(data.get("purge")))
            return self._send_json({"ok": True, "id": acc_id})

        if u.path == "/api/accounts/rename":
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._send_json({"ok": False, "error": "payload inválido"}, 400)
            import accounts as acc_mod
            try:
                acc = acc_mod.rename_account((data.get("id") or "").strip(),
                                             data.get("label") or "")
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)
            return self._send_json({"ok": True, "account": acc})
        if u.path == "/api/accounts":
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._send_json({"ok": False, "error": "payload inválido"}, 400)
            token = (data.get("token") or "").strip()
            label = (data.get("label") or "").strip()
            import accounts as acc_mod
            try:
                info = acc_mod.decode_token(token)
                if not info.get("exp"):
                    raise ValueError("token sem campo exp — não parece um accessToken do ChatGPT")
                if info["exp"] < time.time():
                    raise ValueError("esse token já expirou")
                # real validation: call /me with the token (GET)
                with net.open_get("https://chatgpt.com/backend-api/me",
                                  {"Authorization": "Bearer " + token,
                                   "User-Agent": "Mozilla/5.0", "Accept": "*/*",
                                   "Referer": "https://chatgpt.com/"}, timeout=30) as r:
                    me = json.loads(r.read())
                if not info.get("email"):
                    info["email"] = me.get("email", "")
                acc = acc_mod.add_account(token, label)
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)
            except Exception as e:
                return self._send_json({"ok": False, "error": f"token recusado ({type(e).__name__})"}, 400)
            return self._send_json({"ok": True, "account": acc})
        if u.path == "/api/login":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return self._send_json({"ok": False, "error": "payload inválido"}, 400)
            pw = data.get("password") or ""
            if _check_password(pw):
                return self._send_json({"ok": True, "token": _new_session(),
                                        "idle": IDLE_TIMEOUT})
            time.sleep(0.6)          # freia tentativa em massa
            return self._send_json({"ok": False, "error": "senha incorreta"}, 403)
        self._send_json({"error": "not found"}, 404)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path.startswith("/mcp"):
            # MCP here is JSON-RPC over POST; GET only explains how to use it
            corpo = json.dumps({"error": "use POST neste endpoint",
                                "exemplo": '{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
                                "auth": "Authorization: Bearer <token da conta>"}).encode()
            self.send_response(405)
            self.send_header("Allow", "POST")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
            return
        if u.path.startswith("/api/") and u.path not in PUBLIC:
            if not _valid_session(self.headers.get("X-Auth-Token") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
        if u.path in ROUTES:
            params = dict(urllib.parse.parse_qsl(u.query))
            try:
                body = json.dumps(ROUTES[u.path](params), ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                b = json.dumps({"error": str(e)}).encode()
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            return
        if u.path == "/file":
            return self._serve_file(dict(urllib.parse.parse_qsl(u.query)))
        if u.path == "/api/pii/summary":
            params = dict(urllib.parse.parse_qsl(u.query))
            if not _valid_session(self.headers.get("X-Auth-Token") or params.get("k") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            return self._send_json(api_pii_summary(params))
        if u.path == "/api/pii/groups":
            params = dict(urllib.parse.parse_qsl(u.query))
            if not _valid_session(self.headers.get("X-Auth-Token") or params.get("k") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            return self._send_json(api_pii_groups(params))
        if u.path == "/api/pii/group":
            params = dict(urllib.parse.parse_qsl(u.query))
            if not _valid_session(self.headers.get("X-Auth-Token") or params.get("k") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            return self._send_json(api_pii_group(params))
        if u.path == "/api/pii/items":
            params = dict(urllib.parse.parse_qsl(u.query))
            if not _valid_session(self.headers.get("X-Auth-Token") or params.get("k") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            return self._send_json(api_pii_items(params))
        if u.path == "/api/pii/conv":
            params = dict(urllib.parse.parse_qsl(u.query))
            if not _valid_session(self.headers.get("X-Auth-Token") or params.get("k") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            return self._send_json(api_pii_conv(params))
        if u.path == "/api/export/conv":
            params = dict(urllib.parse.parse_qsl(u.query))
            if not _valid_session(self.headers.get("X-Auth-Token") or params.get("k") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            import export as ex
            cid = params.get("id") or ""
            acc = params.get("account") or ""
            if not cid or not acc:
                return self._send_json({"error": "parâmetros faltando"}, 400)
            kinds = [k for k in (params.get("redact") or "").split(",") if k]
            nome, dados = ex.conv_md_bytes(cid, acc, ocultar_kinds=kinds)
            if not dados:
                return self._send_json({"error": "conversa não encontrada"}, 404)
            return self._send_bytes(dados, "text/markdown; charset=utf-8",
                                    f'attachment; filename="{nome}"')
        if u.path == "/api/export/zip":
            params = dict(urllib.parse.parse_qsl(u.query))
            if not _valid_session(self.headers.get("X-Auth-Token") or params.get("k") or ""):
                return self._send_json({"error": "não autenticado"}, 401)
            import export as ex
            acc = params.get("account") or ""
            if not acc:
                return self._send_json({"error": "conta faltando"}, 400)
            kinds = [k for k in (params.get("redact") or "").split(",") if k]
            destino, n = ex.zip_acervo(acc, incluir_anexos=params.get("files") in ("1", "true"),
                                       ocultar_kinds=kinds)
            dados = destino.read_bytes()
            try:
                destino.unlink()
            except Exception:
                pass
            return self._send_bytes(dados, "application/zip",
                                    f'attachment; filename="{destino.name}"')
        if u.path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def _send_bytes(self, dados, ctype, disposition=""):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(dados)))
        self.send_header("Cache-Control", "no-store")
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        self.wfile.write(dados)

    def _serve_file(self, params):
        """Serves an already downloaded attachment. Needs a valid session (header or ?k=)."""
        import files as fm
        sid = self.headers.get("X-Auth-Token") or params.get("k") or ""
        if not _valid_session(sid):
            return self._send_json({"error": "não autenticado"}, 401)
        account = (params.get("account") or "").strip()
        fid = (params.get("id") or "").strip()
        if not account or not fid:
            return self._send_json({"error": "parâmetros faltando"}, 400)
        p = fm.local_file(account, fid)
        if not p or not p.is_file():
            return self._send_json({"error": "não baixado"}, 404)
        e = fm.load_manifest(account).get(fid, {})
        ctype = e.get("mime") or fm._guess_mime(e.get("name") or p.name) or "application/octet-stream"
        if ctype == "audio/x-wav":
            ctype = "audio/wav"
        data = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("Content-Disposition",
                         f'inline; filename="{e.get("name") or p.name}"')
        self.end_headers()
        self.wfile.write(data)


class S(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    if not _env_password() and not _stored_hash():
        # first run without CHATGPT_EXPLORER_PASSWORD: create a password and print it in the log
        provisoria = secrets.token_urlsafe(9)
        ARCHIVE_BASE.mkdir(parents=True, exist_ok=True)
        AUTH_FILE.write_text(hashlib.sha256(provisoria.encode()).hexdigest())
        try:
            os.chmod(AUTH_FILE, 0o600)
        except Exception:
            pass
        print("=" * 62, flush=True)
        print(f"  senha do painel criada agora: {provisoria}", flush=True)
        print("  ela só aparece aqui; para trocar, defina CHATGPT_EXPLORER_PASSWORD",
              flush=True)
        print("=" * 62, flush=True)
        print("=" * 62, flush=True)
        print(f"  panel password generated: {provisoria}", flush=True)
        print("  set CHATGPT_EXPLORER_PASSWORD to override it", flush=True)
        print("=" * 62, flush=True)
    print(f"escutando em http://{HOST}:{PORT}  (local: http://127.0.0.1:{PORT})", flush=True)
    if HOST not in ("127.0.0.1", "localhost"):
        print(f"AVISO: exposto na rede ({HOST}) — acesso exige a senha; "
              f"sessão expira após {IDLE_TIMEOUT}s de inatividade.", flush=True)
    S((HOST, PORT), H).serve_forever()

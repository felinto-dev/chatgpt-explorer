#!/usr/bin/env python3
"""Read-only sync round for EVERY registered account.

Para cada conta: descobre conversas novas/alteradas, baixa o que falta e reindexa.
Conta com token expirado é marcada como desativada e pulada, sem loop de erro.
Apenas GET — garantido por net.py.
"""
import json, os, pathlib, sqlite3, sys, time, urllib.error, urllib.parse, datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from paths import RAW, BASE, DB  # noqa: E402
import accounts  # noqa: E402
import net  # noqa: E402

MAX_PER_RUN = 45
BUDGET_S = 600
STATE = BASE / "sync_state.json"
LOG = BASE / "sync.log"


def log(*a):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def read_state():
    try:
        st = json.loads(STATE.read_text())
    except Exception:
        return {"accounts": {}}
    if not isinstance(st.get("accounts"), dict):
        return {"accounts": {}}
    return st


def reindex(account_id, motivo=""):
    """Incremental index pass: only new raw files are read. Safe mid-round."""
    import subprocess
    here = pathlib.Path(__file__).resolve().parent
    try:
        rc = subprocess.run([sys.executable, str(here / "build_index.py")],
                            capture_output=True, text=True, timeout=600)
        tail = (rc.stdout or rc.stderr or "").strip().splitlines()[-1:] or [""]
        log(f"[{account_id[:8]}] índice{' (' + motivo + ')' if motivo else ''}: {tail[0]}")
    except Exception as e:
        log(f"[{account_id[:8]}] índice falhou: {type(e).__name__}: {e}")


def write_state(account_id, ok, reason="", running=False, done=None, total=None, rate=None):
    st = read_state()
    entry = {
        "ok": ok,
        "reason": reason,
        "checked_at": int(time.time()),
        "running": bool(running),
        "conversations": len(list(accounts.raw_dir(account_id).glob("*.json"))),
        # conversations per minute observed in this round (drives the ETA in the UI)
        "rate": rate,
    }
    prev = st["accounts"].get(account_id, {})
    # keeps the progress already known when the writer does not report it
    entry["done"] = done if done is not None else prev.get("done")
    entry["total"] = total if total is not None else prev.get("total")
    if rate is None:
        entry["rate"] = prev.get("rate") if running else None
    if running:
        entry["started_at"] = st["accounts"].get(account_id, {}).get("started_at") or int(time.time())
    st["accounts"][account_id] = entry
    try:
        STATE.write_text(json.dumps(st, ensure_ascii=False))
    except Exception:
        pass


def index_file(account_id):
    return BASE / f"index-{account_id}.json"


def headers_for(token):
    return {
        "Authorization": f"Bearer {token}",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": "https://chatgpt.com/",
    }


def to_iso(v):
    if v in (None, ""):
        return ""
    try:
        return datetime.datetime.fromtimestamp(
            float(v), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError, OverflowError):
        s = str(v)
        return (s[:19] + "Z") if len(s) >= 19 else s


def fetch_page(h, offset=0, limit=100):
    url = ("https://chatgpt.com/backend-api/conversations?"
           + urllib.parse.urlencode({"offset": offset, "limit": limit, "order": "updated"}))
    with net.open_get(url, h, timeout=60) as r:
        return json.loads(r.read())


def refresh_recent(aid, h, max_age_s=120):
    """First page only: 1 request. Makes an edited conversation surface within minutes."""
    idx = index_file(aid)
    if not idx.exists():
        return
    marker = BASE / f"recent-{aid}.marker"
    if marker.exists() and (time.time() - marker.stat().st_mtime) < max_age_s:
        return
    try:
        d = fetch_page(h, 0, 100)
    except urllib.error.HTTPError:
        raise
    except Exception as e:
        log(f"[{aid[:8]}] falha na atualização rápida: {type(e).__name__}")
        return
    chunk = d.get("items") or []
    if not chunk:
        return
    items = json.loads(idx.read_text())
    pos = {c.get("id"): i for i, c in enumerate(items)}
    mudou = 0
    for it in chunk:
        i = pos.get(it.get("id"))
        if i is None:
            items.append(it)
            mudou += 1
        elif to_iso(items[i].get("update_time")) != to_iso(it.get("update_time")):
            items[i] = it
            mudou += 1
    marker.write_text("ok")
    if mudou:
        idx.write_text(json.dumps(items, ensure_ascii=False))
        log(f"[{aid[:8]}] topo atualizado: {mudou} conversa(s)")


def refresh_full(aid, h, max_age_h=6):
    idx = index_file(aid)
    if idx.exists() and (time.time() - idx.stat().st_mtime) < max_age_h * 3600:
        return
    items, offset = [], 0
    while True:
        d = fetch_page(h, offset, 100)
        chunk = d.get("items") or []
        items += chunk
        if len(chunk) < 100:
            break
        offset += 100
        time.sleep(0.5)
    if items:
        seen, uniq = set(), []
        for it in items:
            if it.get("id") in seen:
                continue
            seen.add(it.get("id"))
            uniq.append(it)
        idx.write_text(json.dumps(uniq, ensure_ascii=False))
        log(f"[{aid[:8]}] lista renovada: {len(uniq)} conversas")
        # conversations that vanished from the listing are flagged, never deleted
        try:
            import convstate
            sumidas, voltaram = convstate.sync_marks(aid, [c["id"] for c in uniq])
            if sumidas or voltaram:
                log(f"[{aid[:8]}] excluídas: {sumidas} novas, {voltaram} restauradas")
        except Exception as e:
            log(f"[{aid[:8]}] convstate falhou: {type(e).__name__}: {e}")


def stale_ids(aid, index):
    if not DB.exists():
        return []
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    local = {r[0]: r[1] for r in con.execute(
        "SELECT id, update_time FROM conv WHERE COALESCE(account,'')=?", (aid,))}
    con.close()
    out = []
    for c in index:
        cid = c.get("id")
        if cid not in local:
            continue
        srv, loc = to_iso(c.get("update_time")), to_iso(local[cid])
        if srv and loc and srv > loc:
            out.append(cid)
    return out


def drop_from_index(ids):
    if not ids or not DB.exists():
        return
    con = sqlite3.connect(DB)
    for cid in ids:
        con.execute("DELETE FROM msg_fts WHERE conv_id=?", (cid,))
        con.execute("DELETE FROM msg WHERE conv_id=?", (cid,))
        con.execute("DELETE FROM conv WHERE id=?", (cid,))
    con.commit()
    con.close()


def total_conversations():
    return sum(len(list(d.glob("*.json"))) for d in RAW.iterdir() if d.is_dir()) + \
           len(list(RAW.glob("*.json")))


def sync_account(acc):
    aid = acc["id"]
    token = accounts.get_token(aid)
    if not token:
        write_state(aid, False, "sem token")
        return
    h = headers_for(token)
    rawdir = accounts.raw_dir(aid)
    have = {p.stem for p in rawdir.glob("*.json")}

    try:
        refresh_recent(aid, h)
        refresh_full(aid, h)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            log(f"[{aid[:8]}] token recusado ({e.code}) — sincronização desativada")
            write_state(aid, False, "token recusado")
            return
        raise

    # profile memories: snapshot items + summary (summary regenerates only when the source changes)
    try:
        import memories
        r = memories.sync(aid, h)
        log(f"[{aid[:8]}] memórias: {r.get('items')} itens")
    except Exception as e:
        log(f"[{aid[:8]}] memórias falhou: {type(e).__name__}: {e}")

    idx = index_file(aid)
    if not idx.exists():
        # first round for this account: build the full list
        items, offset = [], 0
        while True:
            d = fetch_page(h, offset, 100)
            chunk = d.get("items") or []
            items += chunk
            if len(chunk) < 100:
                break
            offset += 100
            time.sleep(0.5)
        idx.write_text(json.dumps(items, ensure_ascii=False))
        log(f"[{aid[:8]}] lista inicial: {len(items)} conversas")

    index = json.loads(idx.read_text())
    novos = [c["id"] for c in index if c["id"] not in have]
    alterados = [c for c in stale_ids(aid, index) if c not in novos]
    todo = novos + alterados

    if not todo:
        write_state(aid, True)
        return

    log(f"[{aid[:8]}] rodada: {len(novos)} novas + {len(alterados)} alteradas")
    total_alvo = len(have) + len(todo)
    write_state(aid, True, running=True, done=len(have), total=total_alvo)
    t0, ok, baixadas, stop = time.time(), 0, [], False
    try:
        for cid in todo:
            if ok >= MAX_PER_RUN or time.time() - t0 > BUDGET_S:
                break
            for attempt in range(3):
                try:
                    with net.open_get(
                            f"https://chatgpt.com/backend-api/conversation/{cid}", h, timeout=90) as r:
                        body = r.read()
                    json.loads(body)
                    tmp = rawdir / f"{cid}.tmp"
                    tmp.write_bytes(body)
                    tmp.rename(rawdir / f"{cid}.json")
                    ok += 1
                    baixadas.append(cid)
                    decorrido = max((time.time() - t0) / 60.0, 1e-6)
                    write_state(aid, True, running=True, done=len(have) + ok,
                                total=total_alvo, rate=round(ok / decorrido, 3))
                    if ok % 5 == 0:
                        reindex(aid, "parcial")     # make them visible in the UI right away
                    break
                except urllib.error.HTTPError as e:
                    if e.code == 429:
                        wait = int(e.headers.get("retry-after") or 30) + 2
                        if time.time() - t0 + wait > BUDGET_S:
                            log(f"[{aid[:8]}] 429 wait={wait}s -> encerrando rodada")
                            stop = True
                            break
                        time.sleep(wait)
                        continue
                    if e.code in (401, 403):
                        log(f"[{aid[:8]}] token recusado ({e.code}) — sincronização desativada")
                        write_state(aid, False, "token recusado")
                        return
                    time.sleep(3 * (attempt + 1))
                except Exception:
                    time.sleep(3 * (attempt + 1))
            if stop:
                break
            time.sleep(1.0)

    finally:
        # never leave the state stuck on "syncing"
        write_state(aid, True, running=False, done=len(have) + ok, total=total_alvo)
    log(f"[{aid[:8]}] +{ok} baixadas, faltam {max(0, len(todo) - ok)}")
    if ok:
        drop_from_index([c for c in baixadas if c in alterados])
        reindex(aid)
        write_state(aid, True)

    # alternative branches (regenerations/edits), when a new conversation arrives
    if ok:
        try:
            import branches
            rb = branches.varrer(aid)
            log(f"[{aid[:8]}] ramos: {rb['conversas']} conversas, {rb['ramos']} pontos")
        except Exception as e:
            log(f"[{aid[:8]}] ramos falhou: {type(e).__name__}")

    # sensitive-data scan, when a new conversation arrives
    if ok:
        try:
            import sensitive
            rs = sensitive.varrer(aid)
            log(f"[{aid[:8]}] sensíveis: {rs['total']} achados em {rs['conversas']} conversas")
        except Exception as e:
            log(f"[{aid[:8]}] sensíveis falhou: {type(e).__name__}: {e}")

    # indirect-reference scan, when the archive grows
    marker = BASE / "indirect_scan.done"
    total = total_conversations()
    prev = marker.read_text().strip() if marker.exists() else ""
    if prev != str(total):
        import subprocess
        here = pathlib.Path(__file__).resolve().parent
        subprocess.run([sys.executable, str(here / "scan_indirect.py")],
                       capture_output=True, timeout=900)
        marker.write_text(str(total))
        log(f"varredura de referências indiretas refeita sobre {total} conversas")


LOCK = BASE / "sync.lock"


def _lock_acquire():
    """Prevents two concurrent rounds (10-min cron x round of up to 10 min)."""
    for _ in range(2):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                pid = int(LOCK.read_text().strip())
                os.kill(pid, 0)          # processo ainda vivo?
            except (ValueError, ProcessLookupError, OSError):
                LOCK.unlink(missing_ok=True)   # lock órfão, rouba
                continue
            return False
    return False


def _lock_release():
    try:
        LOCK.unlink()
    except FileNotFoundError:
        pass


def main():
    os.chdir(BASE)          # relative paths in helper scripts must not depend on the caller's cwd
    if not _lock_acquire():
        log("rodada anterior ainda em andamento — pulando")
        return
    try:
        _run_rounds()
    finally:
        _lock_release()


def _pool_for(account_id):
    """Proxy pool configured for the account (falls back to the environment)."""
    import proxy as proxy_client
    texto = ""
    try:
        texto = accounts.get_proxy(account_id)
    except Exception:
        texto = ""
    texto = texto or os.environ.get("CHATGPT_EXPLORER_PROXY", "")
    if not texto.strip():
        return None
    try:
        return proxy_client.Pool(proxy_client.parse_pool(texto))
    except ValueError as e:
        log(f"[{account_id[:8]}] proxy inválido: {e}")
        return None


def _run_rounds():
    contas = accounts.list_accounts()
    if not contas:
        log("nenhuma conta cadastrada")
        return
    for acc in contas:
        aid = acc["id"]
        # per-account proxy (or CHATGPT_EXPLORER_PROXY) for every request of this round
        net.set_proxy(_pool_for(aid))
        if acc.get("expired"):
            st = read_state()["accounts"].get(aid, {})
            if st.get("ok") is not False:
                log(f"[{aid[:8]}] token expirado — sincronização desativada")
            write_state(aid, False, "token expirado")
            continue
        try:
            sync_account(acc)
        except urllib.error.HTTPError as e:
            log(f"[{aid[:8]}] HTTP {e.code}")
            write_state(aid, False, f"HTTP {e.code}")
        except Exception as e:
            log(f"[{aid[:8]}] erro: {type(e).__name__}")
            write_state(aid, False, type(e).__name__)


if __name__ == "__main__":
    main()

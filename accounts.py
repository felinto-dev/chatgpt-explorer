"""Accounts of the archive: each one with its accessToken, stored in secrets.db.

Uma "conta" é identificada pelo `chatgpt_account_id` que vem dentro do JWT, então o
mesmo e-mail trocando de token continua sendo a mesma conta (o token é atualizado).
"""
import base64
import json
import os
import pathlib
import sqlite3
import time

BASE = pathlib.Path(os.environ.get("CHATGPT_ARCHIVE_DIR",
                                   pathlib.Path.home() / ".local/share/chatgpt-archive"))
SECRETS_DB = BASE / "secrets.db"

NS_AUTH = "https://api.openai.com/auth"
NS_PROFILE = "https://api.openai.com/profile"


def _ensure_schema():
    """Adds the `proxy` column to databases created before it existed."""
    if not SECRETS_DB.exists():
        return
    con = sqlite3.connect(SECRETS_DB)
    try:
        colunas = {linha[1] for linha in con.execute("PRAGMA table_info(account)")}
        if colunas and "proxy" not in colunas:
            con.execute("ALTER TABLE account ADD COLUMN proxy TEXT")
            con.commit()
    finally:
        con.close()


def _connect(rw=False):
    if rw:
        con = sqlite3.connect(SECRETS_DB)
        con.execute("""CREATE TABLE IF NOT EXISTS account (
            id TEXT PRIMARY KEY,
            label TEXT,
            email TEXT,
            plan TEXT,
            token TEXT NOT NULL,
            added_at INTEGER,
            updated_at INTEGER,
            proxy TEXT)""")
        con.commit()
        os.chmod(SECRETS_DB, 0o600)
        return con
    if not SECRETS_DB.exists():
        return None
    c = sqlite3.connect(f"file:{SECRETS_DB}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


_ensure_schema()


def decode_token(tok):
    """Reads the JWT payload (without verifying the signature — metadata only)."""
    try:
        p = tok.strip().split(".")[1]
        p += "=" * (-len(p) % 4)
        d = json.loads(base64.urlsafe_b64decode(p))
    except Exception:
        return {}
    auth = d.get(NS_AUTH) or {}
    prof = d.get(NS_PROFILE) or {}
    return {
        "account_id": auth.get("chatgpt_account_id") or "",
        "email": prof.get("email") or "",
        "name": prof.get("name") or "",
        "plan": auth.get("chatgpt_plan_type") or "",
        "exp": int(d.get("exp") or 0),
    }


def list_accounts():
    con = _connect()
    out = []
    if con is not None:
        try:
            for r in con.execute("SELECT id,label,email,plan,token,added_at,updated_at,proxy "
                                 "FROM account ORDER BY added_at"):
                info = decode_token(r["token"])
                out.append({
                    "id": r["id"],
                    "label": r["label"] or r["email"] or r["id"],
                    "email": r["email"],
                    "plan": r["plan"],
                    "added_at": r["added_at"],
                    "updated_at": r["updated_at"],
                    "proxy": r["proxy"] or "",
                    "exp": info.get("exp", 0),
                    "days_left": int((info.get("exp", 0) - time.time()) // 86400) if info.get("exp") else None,
                    "hours_left": int((info.get("exp", 0) - time.time()) // 3600) if info.get("exp") else None,
                    "minutes_left": int((info.get("exp", 0) - time.time()) // 60) if info.get("exp") else None,
                    "expired": bool(info.get("exp") and time.time() > info["exp"]),
                })
        except sqlite3.Error:
            pass
        finally:
            con.close()
    return out


def get_proxy(account_id):
    """Proxy list configured for this account (one per line), or ""."""
    con = _connect()
    if con is None:
        return ""
    try:
        row = con.execute("SELECT proxy FROM account WHERE id=?", (account_id,)).fetchone()
        return (row["proxy"] if row else "") or ""
    except sqlite3.Error:
        return ""
    finally:
        con.close()


def set_proxy(account_id, texto):
    """Stores the proxy list for one account. Empty string disables it."""
    con = _connect(rw=True)
    try:
        con.execute("UPDATE account SET proxy=?, updated_at=? WHERE id=?",
                    ((texto or "").strip(), int(time.time()), account_id))
        con.commit()
    finally:
        con.close()


def get_token(account_id):
    con = _connect()
    if con is None:
        return ""
    try:
        row = con.execute("SELECT token FROM account WHERE id=?", (account_id,)).fetchone()
        return (row["token"] if row else "") or ""
    except sqlite3.Error:
        return ""
    finally:
        con.close()


def get_account(account_id):
    for a in list_accounts():
        if a["id"] == account_id:
            return a
    return None


def first_account():
    acc = list_accounts()
    return acc[0] if acc else None


def add_account(token, label=""):
    """Registers or updates an account from its token. Returns the record."""
    tok = (token or "").strip()
    if not tok.startswith("eyJ"):
        raise ValueError("isso não parece um accessToken (deve começar com 'eyJ')")
    info = decode_token(tok)
    if not info.get("exp"):
        raise ValueError("token sem campo exp — não é um JWT válido")
    if info["exp"] < time.time():
        raise ValueError("token já expirado")
    aid = info.get("account_id") or ("acc-" + str(abs(hash(tok)))[:10])
    now = int(time.time())
    con = _connect(rw=True)
    try:
        con.execute("""INSERT INTO account(id,label,email,plan,token,added_at,updated_at)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                         token=excluded.token, email=excluded.email, plan=excluded.plan,
                         label=CASE WHEN excluded.label<>'' THEN excluded.label ELSE account.label END,
                         updated_at=excluded.updated_at""",
                    (aid, label or info.get("email", ""), info.get("email", ""),
                     info.get("plan", ""), tok, now, now))
        con.commit()
    finally:
        con.close()
    return get_account(aid)


def rename_account(account_id, label):
    """Changes the visible nickname of an account."""
    lbl = (label or "").strip()
    if not lbl:
        raise ValueError("o apelido não pode ficar vazio")
    if len(lbl) > 60:
        raise ValueError("apelido muito longo (máx. 60 caracteres)")
    con = _connect(rw=True)
    try:
        cur = con.execute("UPDATE account SET label=?, updated_at=? WHERE id=?",
                          (lbl, int(time.time()), account_id))
        con.commit()
        if cur.rowcount == 0:
            raise ValueError("conta não encontrada")
    finally:
        con.close()
    return get_account(account_id)


def remove_account(account_id, purge=False):
    """Removes the account. purge=True also deletes its downloaded files."""
    import shutil
    con = _connect(rw=True)
    try:
        con.execute("DELETE FROM account WHERE id=?", (account_id,))
        con.commit()
    finally:
        con.close()
    if purge:
        d = BASE / "raw" / account_id
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        for f in (BASE / f"index-{account_id}.json",
                  BASE / f"projects-{account_id}.json",
                  BASE / f"recent-{account_id}.marker"):
            try:
                f.unlink()
            except FileNotFoundError:
                pass
        # drop this account's conversations from the index
        try:
            import sqlite3 as _s
            db = BASE / "chatgpt.db"
            if db.exists():
                c2 = _s.connect(db)
                c2.execute("DELETE FROM msg_fts WHERE conv_id IN "
                           "(SELECT id FROM conv WHERE COALESCE(account,'')=?)", (account_id,))
                c2.execute("DELETE FROM msg WHERE conv_id IN "
                           "(SELECT id FROM conv WHERE COALESCE(account,'')=?)", (account_id,))
                c2.execute("DELETE FROM conv WHERE COALESCE(account,'')=?", (account_id,))
                c2.commit()
                c2.close()
        except Exception:
            pass
    return True


def renew_token(account_id, token):
    """Replaces the token of an existing account, requiring it to be the same account."""
    tok = (token or "").strip()
    if not tok.startswith("eyJ"):
        raise ValueError("isso não parece um accessToken (deve começar com 'eyJ')")
    info = decode_token(tok)
    if not info.get("exp"):
        raise ValueError("token sem campo exp — não é um JWT válido")
    if info["exp"] < time.time():
        raise ValueError("esse token já expirou")
    if info.get("account_id") and info["account_id"] != account_id:
        raise ValueError("esse token é de OUTRA conta — use “+ conta” para cadastrá-la")
    con = _connect(rw=True)
    try:
        cur = con.execute("UPDATE account SET token=?, email=?, plan=?, updated_at=? WHERE id=?",
                          (tok, info.get("email", ""), info.get("plan", ""),
                           int(time.time()), account_id))
        con.commit()
        if cur.rowcount == 0:
            raise ValueError("conta não encontrada")
    finally:
        con.close()
    return get_account(account_id)


def raw_dir(account_id):
    """Folder with the raw JSON payloads of an account."""
    d = BASE / "raw" / account_id
    d.mkdir(parents=True, exist_ok=True)
    return d

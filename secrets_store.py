"""Armazenamento do token de sessão em SQLite (arquivo separado).

Por que separado de chatgpt.db: `build_index.py --rebuild` apaga e recria o banco do
arquivo. Se o token morasse lá, um rebuild o destruiria — e qualquer cópia do
chatgpt.db (backup, envio para outra máquina) levaria a credencial junto.
"""
import os
import pathlib
import sqlite3

BASE = pathlib.Path(os.environ.get("CHATGPT_ARCHIVE_DIR",
                                   pathlib.Path.home() / ".local/share/chatgpt-archive"))
SECRETS_DB = BASE / "secrets.db"
LEGACY_TXT = BASE / "token.txt"


def _connect(rw=False):
    if rw:
        con = sqlite3.connect(SECRETS_DB)
        con.execute("CREATE TABLE IF NOT EXISTS secret (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        con.commit()
        os.chmod(SECRETS_DB, 0o600)
        return con
    if not SECRETS_DB.exists():
        return None
    return sqlite3.connect(f"file:{SECRETS_DB}?mode=ro", uri=True)


def get_token():
    """Token atual. Prefere o SQLite; cai no token.txt só para migração."""
    con = _connect()
    if con is not None:
        try:
            row = con.execute("SELECT v FROM secret WHERE k='access_token'").fetchone()
            if row and row[0]:
                return row[0].strip()
        except sqlite3.Error:
            pass
        finally:
            con.close()
    if LEGACY_TXT.exists():
        return LEGACY_TXT.read_text().strip()
    return ""


def set_token(tok):
    con = _connect(rw=True)
    try:
        con.execute("INSERT INTO secret(k, v) VALUES('access_token', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (tok.strip(),))
        con.commit()
    finally:
        con.close()


def has_token():
    return bool(get_token())

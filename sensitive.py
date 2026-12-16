#!/usr/bin/env python3
"""Sensitive-data scan over the local archive.

Reads only the SQLite index. Writes its findings into a `pii` table in the same
database, so the UI can list them and the export can hide what the user chooses.
Nothing is masked while reading: the interface shows the value, highlighted.
"""
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

# absolute: the sync cron may be started from any working directory
BASE_DB = str(Path(__file__).resolve().parent / "chatgpt.db")

KINDS = {
    "cpf": "CPF",
    "cnpj": "CNPJ",
    "email": "e-mail",
    "telefone": "telefone",
    "cartao": "cartão",
    "cep": "CEP",
    "jwt": "token JWT",
    "chave": "API key",
    "senha": "password",
}

# ---------------------------------------------------------------- validation

def _digitos(s):
    return re.sub(r"\D", "", s or "")


def cpf_valido(s):
    d = _digitos(s)
    if len(d) != 11 or len(set(d)) == 1:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        dig = (soma * 10) % 11 % 10
        if dig != int(d[n]):
            return False
    return True


def cnpj_valido(s):
    d = _digitos(s)
    if len(d) != 14 or len(set(d)) == 1:
        return False
    for n in (12, 13):
        pesos = ([5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2] if n == 12 else
                 [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
        soma = sum(int(d[i]) * pesos[i] for i in range(n))
        resto = soma % 11
        dig = 0 if resto < 2 else 11 - resto
        if dig != int(d[n]):
            return False
    return True


def telefone_valido(s):
    d = _digitos(s)
    if d.startswith("55") and len(d) in (12, 13):
        d = d[2:]
    if len(d) not in (10, 11):
        return False
    ddd, resto = int(d[:2]), d[2:]
    if ddd < 11:
        return False
    if resto[0] not in "23459":          # fixo ou celular; 0/1/8 não abrem número
        return False
    return len(set(resto)) > 2            # evita 00000000 / 99999999


def _luhn(d):
    soma, alt = 0, False
    for ch in reversed(d):
        n = int(ch)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        soma += n
        alt = not alt
    return soma % 10 == 0


ELO = {"4011", "4312", "4389", "4514", "4576", "5041", "5066", "5067", "5090",
       "6277", "6362", "6363", "6516", "6550"}


def senha_valida(s):
    """`Password:` followed by a line break used to capture the next line's word."""
    s = (s or "").strip()
    if len(s) < 4:
        return False
    if len(s) >= 6:
        return True
    return any(c.isdigit() or not c.isalnum() for c in s)


def cartao_valido(s):
    """Luhn alone is not enough: 1 in 10 random 15-16 digit numbers passes it.
    This also requires a valid BIN, the length that BIN implies and the usual
    grouping when a separator is present."""
    d = _digitos(s)
    if len(d) not in (15, 16) or len(set(d)) == 1 or not _luhn(d):
        return False
    grupos = tuple(len(g) for g in re.split(r"[\s-]+", s.strip()) if g)
    # 15 digits without Amex's 4-6-5 grouping is indistinguishable from an id
    if len(d) == 15 and grupos != (4, 6, 5):
        return False
    if len(d) == 16 and len(grupos) > 1 and grupos != (4, 4, 4, 4):
        return False
    p2, p3, p4, p6 = d[:2], d[:3], d[:4], d[:6]
    if p6 in ELO or p2 == "35":                       # Elo / JCB
        return len(d) == 16
    if p2 in ("34", "37"):                            # Amex
        return len(d) == 15
    if d[0] == "4" and p4 not in ELO:                 # Visa
        return len(d) == 16
    if p2 in ("51", "52", "53", "54", "55"):           # Mastercard
        return len(d) == 16
    if p4.isdigit() and 2221 <= int(p4) <= 2720:      # Mastercard 2-series
        return len(d) == 16
    if p4 == "6011" or p2 == "65" or (p3.isdigit() and 644 <= int(p3) <= 649):
        return len(d) == 16                           # Discover
    if p2 in ("36", "38"):                            # Diners
        return len(d) == 16
    return False


# ---------------------------------------------------------------- patterns

RE = {
    "cpf": re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"),
    "cnpj": re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b"),
    "email": re.compile(r"\b[\w.+-]{2,}@[\w-]{2,}(\.[\w-]{2,})+\b"),
    "telefone": re.compile(
        r"(?<![\d/])(?:\+55[\s.-]?)?(?:\(?\d{2}\)?[\s.-]?)?9?\d{4}[\s.-]?\d{4}(?![\d/])"),
    "cartao": re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    "cep": re.compile(r"\b\d{5}-\d{3}\b"),
    "jwt": re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"),
    "chave": re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|"
                        r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})"),
    "senha": re.compile(r"(?i)\b(?:senha|password|passwd|pwd|pin)[ \t]*[:=][ \t]*(\S{4,})"),
}

VALIDA = {"cpf": cpf_valido, "cnpj": cnpj_valido, "cartao": cartao_valido,
          "senha": senha_valida}


COLADO = set("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_/=&#%")


def _colado(n, m):
    """True when the number is glued to text/URL (id, file name, acronym)."""
    i, j = m.start(), m.end()
    antes = n[i - 1] if i > 0 else ""
    depois = n[j] if j < len(n) else ""
    return antes in COLADO or depois in COLADO


def achar(texto):
    """List of (kind, value) found in the text, already validated and deduplicated."""
    if not texto:
        return []
    achados, vistos = [], set()
    n = unicodedata.normalize("NFC", texto)
    for kind, rx in RE.items():
        for m in rx.finditer(n):
            val = (m.group(1) if kind == "senha" else m.group(0)).strip()
            if kind == "cartao" and _colado(n, m):
                continue
            chk = VALIDA.get(kind)
            if chk and not chk(val):
                continue
            if kind == "telefone" and not telefone_valido(val):
                continue
            chave = (kind, val)
            if chave in vistos:
                continue
            vistos.add(chave)
            achados.append(chave)
    return achados


# ---------------------------------------------------------------- scan

def garantir_tabela(c):
    c.execute("""CREATE TABLE IF NOT EXISTS pii(
        msg_id INTEGER, conv_id TEXT, account TEXT, kind TEXT, value TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_pii_conv ON pii(conv_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_pii_kind ON pii(kind, account)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_pii_msg ON pii(msg_id)")


def varrer(account=None, db=BASE_DB, progresso=True):
    c = sqlite3.connect(db, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        garantir_tabela(c)
        where, args = "", []
        if account:
            where = "WHERE COALESCE(cv.account,'') = ?"
            args.append(account)
            c.execute("DELETE FROM pii WHERE account = ?", (account,))
        else:
            c.execute("DELETE FROM pii")
        rows = c.execute(
            f"SELECT m.id, m.conv_id, cv.account, m.text FROM msg m "
            f"JOIN conv cv ON cv.id = m.conv_id {where}", args).fetchall()
        lote = []
        for i, r in enumerate(rows, 1):
            for kind, val in achar(r["text"]):
                lote.append((r["id"], r["conv_id"], r["account"] or "", kind, val))
            if len(lote) >= 4000:
                c.executemany("INSERT INTO pii VALUES(?,?,?,?,?)", lote)
                lote = []
            if progresso and i % 10000 == 0:
                print(f"  {i}/{len(rows)} mensagens", flush=True)
        if lote:
            c.executemany("INSERT INTO pii VALUES(?,?,?,?,?)", lote)
        c.commit()
        return resumo(c, account)
    finally:
        c.close()


def resumo(c, account=None):
    where, args = "", []
    if account:
        where = "WHERE account = ?"
        args.append(account)
    por_kind = {r["kind"]: r["n"] for r in c.execute(
        f"SELECT kind, COUNT(*) n FROM pii {where} GROUP BY kind ORDER BY n DESC", args)}
    tot = c.execute(f"SELECT COUNT(*) FROM pii {where}", args).fetchone()[0]
    convs = c.execute(f"SELECT COUNT(DISTINCT conv_id) FROM pii {where}", args).fetchone()[0]
    return {"total": tot, "conversas": convs, "por_kind": por_kind}


if __name__ == "__main__":
    acc = sys.argv[1] if len(sys.argv) > 1 else None
    r = varrer(acc)
    print(f"total {r['total']} achados em {r['conversas']} conversas")
    for k, v in r["por_kind"].items():
        print(f"  {KINDS.get(k, k):12s} {v}")

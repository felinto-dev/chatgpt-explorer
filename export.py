#!/usr/bin/env python3
"""Exportação do acervo: markdown por conversa e zip do conjunto.

Nada aqui toca a API do ChatGPT — lê só o índice local e os arquivos baixados.
"""
import datetime
import io
import json
import pathlib
import re
import sqlite3
import time
import zipfile

import files as fm

BASE = pathlib.Path(__file__).resolve().parent
DB = BASE / "chatgpt.db"
TZ = datetime.timezone(datetime.timedelta(hours=-3))     # America/Recife


def _conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def _iso(v):
    return (v or "").strip()


def _dt(iso):
    """ISO UTC -> datetime local."""
    if not iso:
        return None
    try:
        d = datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")
        return d.replace(tzinfo=datetime.timezone.utc).astimezone(TZ)
    except Exception:
        return None


def _dia(iso):
    d = _dt(iso)
    return d.strftime("%d/%m/%Y") if d else ""


def _hora(iso):
    d = _dt(iso)
    return d.strftime("%H:%M") if d else ""


def _slug(s, n=60):
    s = re.sub(r"[^\w\s-]", "", (s or "").lower(), flags=re.UNICODE)
    s = re.sub(r"[\s_]+", "-", s).strip("-")
    return (s[:n] or "conversa")


def _limpar_citacoes(t):
    """Remove marcadores internos de citação do ChatGPT."""
    t = re.sub(r"[\ue200][^\ue201]*[\ue201]", "", t or "")
    t = re.sub(r"【\d+†[^】]*】", "", t)
    return re.sub(r"[ \t]{2,}", " ", t)


def _json_bonito(t):
    s = (t or "").strip()
    if not (s.startswith("{") or s.startswith("[")):
        return t
    try:
        v = json.loads(s)
    except Exception:
        return t
    out = json.dumps(v, ensure_ascii=False, indent=2)
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), out)


ROTULOS = {"cpf": "CPF oculto", "cnpj": "CNPJ oculto", "email": "e-mail oculto",
           "telefone": "telefone oculto", "cartao": "cartão oculto", "cep": "CEP oculto",
           "jwt": "token oculto", "chave": "chave oculta", "senha": "senha oculta"}


def valores_sensiveis(conv_id, kinds=None):
    """Valores marcados pela varredura, opcionalmente filtrados por tipo."""
    c = _conn()
    try:
        rows = c.execute("SELECT kind, value FROM pii WHERE conv_id = ?", (conv_id,)).fetchall()
        if not rows:
            return {}
        out = {}
        for r in rows:
            if kinds and r["kind"] not in kinds:
                continue
            out.setdefault(r["kind"], set()).add(r["value"])
        return out
    except sqlite3.Error:
        return {}
    finally:
        c.close()


def ocultar(texto, vals):
    """Troca cada valor por um marcador do seu tipo, do mais longo ao mais curto."""
    if not texto or not vals:
        return texto
    pares = [(v, ROTULOS.get(k, "dado oculto")) for k, vs in vals.items() for v in vs if v]
    for valor, marca in sorted(pares, key=lambda p: -len(p[0])):
        if valor in texto:
            texto = texto.replace(valor, "[" + marca + "]")
    return texto


def nome_arquivo(conv, account_id):
    """AAAA-MM-DD_titulo_id-curto.md"""
    dia = (_iso(conv["create_time"]) or "")[:10] or time.strftime("%Y-%m-%d")
    cid = conv["id"]
    return f"{dia}_{_slug(conv['title'])}_{cid[:8]}.md"


def conv_markdown(conv, msgs, account_id, incluir_anexos=True, ocultar_kinds=None):
    """Markdown de uma conversa, com frontmatter. `ocultar_kinds` mascara os
    dados sensíveis daqueles tipos (só na exportação; a leitura nunca mascara)."""
    ocultos = valores_sensiveis(conv["id"], ocultar_kinds) if ocultar_kinds else {}
    anexos = {}
    if incluir_anexos:
        for e in fm.conv_files(account_id, conv["id"]):
            anexos.setdefault(e.get("ts_iso") or "", []).append(e)

    fontes = sum(len((json.loads(m["extra"]).get("refs") or []))
                 for m in msgs if m["extra"] and '"refs"' in m["extra"])

    fm_lines = [
        "---",
        f'title: "{str(conv["title"] or "").replace(chr(34), chr(39))}"',
        f"id: {conv['id']}",
        f"account: {account_id}",
        f"created: {_iso(conv['create_time'])}",
        f"updated: {_iso(conv['update_time'])}",
        f"model: {conv['model'] or ''}",
        f"project: {conv['gizmo'] or ''}",
        f"messages: {len(msgs)}",
        f"sources: {fontes}",
        f"exported: {datetime.datetime.now(TZ).strftime('%Y-%m-%dT%H:%M:%S%z')}",
        "---",
        "",
        f"# {conv['title'] or '(sem título)'}",
        "",
    ]

    corpo, dia_atual = [], ""
    for m in msgs:
        dia = _dia(m["ts"])
        if dia and dia != dia_atual:
            dia_atual = dia
            corpo.append(f"\n---\n\n## {dia}\n")

        try:
            x = json.loads(m["extra"]) if m["extra"] else {}
        except Exception:
            x = {}

        papel = {"user": "você", "assistant": "gpt"}.get(m["role"], "ferramenta")
        hora = _hora(m["ts"])
        texto = _limpar_citacoes(m["text"] or "")
        if ocultos:
            texto = ocultar(texto, ocultos)

        if m["role"] == "tool":
            titulo = x.get("tool") or "ferramenta"
            corpo.append(f"\n### ⚙ {titulo}" + (f" · {hora}" if hora else "") + "\n")
            if x.get("results"):
                doms = ", ".join(f"{r['d']} ({r['n']})" for r in x["results"] if r.get("d"))
                if doms:
                    corpo.append(f"> busca: {doms}\n")
            if texto:
                corpo.append("```json\n" + _json_bonito(texto)[:6000] + "\n```\n")
            continue

        if not texto and not x:
            continue

        corpo.append(f"\n### {papel}" + (f" · {hora}" if hora else "") + "\n")
        if texto:
            corpo.append((("```\n" + _json_bonito(texto) + "\n```") if x.get("code") else texto) + "\n")

        if x.get("thoughts"):
            corpo.append("\n<details><summary>raciocínio</summary>\n")
            for t in x["thoughts"]:
                corpo.append(f"- {t}")
            corpo.append("\n</details>\n")
        if x.get("recap"):
            corpo.append(f"\n*{x['recap']}*\n")

        if x.get("refs"):
            corpo.append("\n**Fontes:**\n")
            for i, r in enumerate(x["refs"], 1):
                if r.get("u"):
                    corpo.append(f"{i}. [{r['t']}]({r['u']})" + (f" · {r['d']}" if r.get("d") else ""))
                else:
                    corpo.append(f"{i}. {r['t']} (arquivo)")
            corpo.append("")

        for e in anexos.get(m["ts"] or "", []):
            alvo = f"files/{account_id}/{e.get('file') or e['file_id']}"
            if e.get("local") and (e.get("mime") or "").startswith("image/"):
                corpo.append(f"\n![{e.get('name')}]({alvo})")
            else:
                corpo.append(f"\n[📎 {e.get('name')}]({alvo})")

    return "\n".join(fm_lines + corpo) + "\n"


def conv_md_bytes(conv_id, account_id, ocultar_kinds=None):
    c = _conn()
    try:
        conv = c.execute("SELECT * FROM conv WHERE id=?", (conv_id,)).fetchone()
        if not conv:
            return None, None
        msgs = c.execute("SELECT idx,role,ts,text,extra FROM msg WHERE conv_id=? ORDER BY idx",
                         (conv_id,)).fetchall()
    finally:
        c.close()
    return nome_arquivo(conv, account_id), conv_markdown(
        conv, msgs, account_id, ocultar_kinds=ocultar_kinds).encode()


def zip_acervo(account_id, incluir_anexos=True, destino=None, ocultar_kinds=None):
    """Zip com todas as conversas (.md) e, opcionalmente, os anexos."""
    c = _conn()
    try:
        convs = c.execute(
            "SELECT * FROM conv WHERE COALESCE(account,'')=? ORDER BY create_time",
            (account_id,)).fetchall()
        destino = destino or (BASE / "exports" / f"acervo-{account_id[:8]}-{time.strftime('%Y%m%d')}.zip")
        destino.parent.mkdir(parents=True, exist_ok=True)
        n = 0
        with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            indice = []
            for i, conv in enumerate(convs, 1):
                msgs = c.execute("SELECT idx,role,ts,text,extra FROM msg WHERE conv_id=? ORDER BY idx",
                                 (conv["id"],)).fetchall()
                nome = nome_arquivo(conv, account_id)
                z.writestr(nome, conv_markdown(conv, msgs, account_id, incluir_anexos,
                                               ocultar_kinds).encode())
                indice.append(f"{i}. [{conv['title'] or '(sem título)'}]({nome}) — {_dia(conv['create_time'])}")
                n += 1
            cabeca = "# Índice\n\n"
            if ocultar_kinds:
                cabeca += ("> Exportado com dados sensíveis ocultos: "
                           + ", ".join(sorted(ROTULOS.get(k, k) for k in ocultar_kinds)) + ".\n\n")
            z.writestr("indice.md", (cabeca + "\n".join(indice) + "\n").encode())
            if incluir_anexos:
                d = BASE / "files" / account_id
                if d.exists():
                    for p in d.iterdir():
                        if p.is_file():
                            z.write(p, f"files/{account_id}/{p.name}")
        return destino, n
    finally:
        c.close()


if __name__ == "__main__":
    import sys
    import accounts as _acc
    _primeira = _acc.first_account()
    aid = sys.argv[1] if len(sys.argv) > 1 else (_primeira["id"] if _primeira else "")
    if not aid:
        raise SystemExit("informe o id da conta: python3 export.py <account_id>")
    caminho, n = zip_acervo(aid, incluir_anexos=("--files" in sys.argv))
    print(f"{n} conversas → {caminho} ({caminho.stat().st_size/1048576:.1f} MB)")

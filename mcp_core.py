#!/usr/bin/env python3
"""Núcleo do MCP do ChatGPT Explorer — ferramentas somente leitura.

Cada instância atende um escopo: `escopo=None` (todas as contas) ou o id de uma
conta, e nesse caso toda consulta é filtrada e toda leitura confere se o item
pertence a ela. O banco é aberto em `mode=ro` com `PRAGMA query_only`.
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
LIMITE_TEXTO = 40000
PROTOCOLO = "2025-06-18"


def db():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    return con


def _esc(escopo):
    return (escopo or "").strip()


def contas():
    con = db()
    try:
        return [dict(r) for r in con.execute(
            "SELECT account, COUNT(*) AS conversas, MIN(create_time) AS inicio, "
            "MAX(update_time) AS fim FROM conv GROUP BY account ORDER BY 2 DESC")]
    finally:
        con.close()


def fts_query(texto):
    palavras = [p for p in re.findall(r"[\wÀ-ÿ]{2,}",
                                      unicodedata.normalize("NFC", texto or ""))]
    if not palavras:
        return ""
    return " ".join(f'"{p}"*' for p in palavras[:8])


def limpar(txt):
    return (txt or "").replace("\x01", "«").replace("\x02", "»").strip()


def corta(txt, limite=LIMITE_TEXTO):
    txt = txt or ""
    if len(txt) <= limite:
        return txt, False
    return txt[:limite] + "\n\n… (truncado)", True


def dono(cid, escopo):
    """Conta dona da conversa, ou None se não existe."""
    con = db()
    try:
        r = con.execute("SELECT account FROM conv WHERE id = ?", (cid,)).fetchone()
        return r["account"] if r else None
    finally:
        con.close()


def pertence(cid, escopo):
    d = dono(cid, escopo)
    if d is None:
        return False, f"conversa {cid} não encontrada"
    if _esc(escopo) and d != _esc(escopo):
        return False, "essa conversa pertence a outra conta"
    return True, ""


# ---------------------------------------------------------------- ferramentas
def t_estatisticas(args, escopo):
    cond, arg = ("WHERE account = ?", (_esc(escopo),)) if _esc(escopo) else ("", ())
    con = db()
    try:
        total = con.execute(f"SELECT COUNT(*) c, SUM(n_msg) m FROM conv {cond}", arg).fetchone()
        periodo = con.execute(
            f"SELECT MIN(create_time) a, MAX(update_time) b FROM conv {cond}", arg).fetchone()
        pc, pa = ("WHERE account = ?", (_esc(escopo),)) if _esc(escopo) else ("", ())
        sens = con.execute(
            f"SELECT COUNT(*) c, COUNT(DISTINCT conv_id) v FROM pii {pc}", pa).fetchone()
        if _esc(escopo):
            ramos = con.execute(
                "SELECT COUNT(DISTINCT b.conv_id) c FROM branch b "
                "JOIN conv cv ON cv.id = b.conv_id WHERE cv.account = ?",
                (_esc(escopo),)).fetchone()["c"]
        else:
            ramos = con.execute(
                "SELECT COUNT(DISTINCT conv_id) c FROM branch").fetchone()["c"]
    finally:
        con.close()
    projetos, anexos = 0, 0
    for p in sorted(BASE.glob("projects-*.json")):
        acc = p.stem.replace("projects-", "")
        if _esc(escopo) and acc != _esc(escopo):
            continue
        try:
            projetos += len(json.loads(p.read_text()).get("items") or [])
        except Exception:
            pass
    for p in sorted(BASE.glob("files-manifest-*.json")):
        acc = p.stem.replace("files-manifest-", "")
        if _esc(escopo) and acc != _esc(escopo):
            continue
        try:
            anexos += sum(1 for e in json.loads(p.read_text()).values() if e.get("local"))
        except Exception:
            pass
    saida = {"conversas": total["c"], "mensagens": total["m"],
             "periodo": {"de": periodo["a"], "ate": periodo["b"]},
             "projetos": projetos, "anexos_baixados": anexos,
             "dados_sensiveis": {"achados": sens["c"], "conversas": sens["v"]},
             "conversas_com_versoes": ramos}
    saida["contas"] = ([c for c in contas() if c["account"] == _esc(escopo)]
                       if _esc(escopo) else contas())
    if _esc(escopo):
        saida["escopo"] = _esc(escopo)
    return saida


def t_buscar(args, escopo):
    q = (args.get("texto") or args.get("query") or "").strip()
    if not q:
        return {"erro": "informe 'texto'"}
    limite = min(int(args.get("limite") or 10), 50)
    fq = fts_query(q)
    if not fq:
        return {"itens": [], "total": 0}
    conta = _esc(escopo) or (args.get("conta") or "").strip()
    cond = " AND c.account = ?" if conta else ""
    arg = (conta,) if conta else ()
    con = db()
    try:
        linhas = con.execute(f"""
            SELECT c.id, c.title, c.account, c.create_time, c.update_time, c.n_msg,
                   COUNT(*) AS hits
            FROM msg_fts JOIN conv c ON c.id = msg_fts.conv_id
            WHERE msg_fts MATCH ?{cond}
            GROUP BY c.id ORDER BY hits DESC, c.update_time DESC LIMIT ?""",
            (fq, *arg, limite)).fetchall()
        itens = []
        for r in linhas:
            tr = con.execute("""
                SELECT snippet(msg_fts, 0, char(1), char(2), ' … ', 24) s
                FROM msg_fts WHERE msg_fts MATCH ? AND conv_id = ? LIMIT 1""",
                (fq, r["id"])).fetchone()
            itens.append({"id": r["id"], "titulo": r["title"], "conta": r["account"],
                          "atualizada": r["update_time"], "mensagens": r["n_msg"],
                          "trechos": r["hits"], "trecho": limpar(tr["s"] if tr else "")})
        return {"total": len(itens), "itens": itens}
    finally:
        con.close()


def t_listar(args, escopo):
    limite = min(int(args.get("limite") or 20), 100)
    offset = max(int(args.get("offset") or 0), 0)
    conta = _esc(escopo) or (args.get("conta") or "").strip()
    projeto = (args.get("projeto") or "").strip()
    ordem = {"recentes": "update_time DESC", "antigas": "create_time ASC",
             "criadas": "create_time DESC"}.get(args.get("ordem") or "recentes",
                                                "update_time DESC")
    cond, arg = [], []
    if conta:
        cond.append("account = ?"); arg.append(conta)
    if projeto:
        cond.append("gizmo = ?"); arg.append(projeto)
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    con = db()
    try:
        total = con.execute(f"SELECT COUNT(*) c FROM conv {where}", arg).fetchone()["c"]
        linhas = con.execute(
            f"SELECT id, title, account, create_time, update_time, n_msg, n_user, gizmo "
            f"FROM conv {where} ORDER BY {ordem} LIMIT ? OFFSET ?", (*arg, limite, offset)
        ).fetchall()
        return {"total": total, "itens": [dict(r) for r in linhas]}
    finally:
        con.close()


def t_ler(args, escopo):
    cid = (args.get("id") or "").strip()
    if not cid:
        return {"erro": "informe 'id' (use buscar_conversas ou listar_conversas)"}
    ok, msg = pertence(cid, escopo)
    if not ok:
        return {"erro": msg}
    limite = max(int(args.get("max_caracteres") or 20000), 1000)
    ferramentas = bool(args.get("incluir_ferramentas"))
    con = db()
    try:
        cv = con.execute("SELECT * FROM conv WHERE id = ?", (cid,)).fetchone()
        linhas = con.execute(
            "SELECT idx, role, ts, text FROM msg WHERE conv_id = ? ORDER BY idx", (cid,)).fetchall()
    finally:
        con.close()
    msgs, usado, truncado = [], 0, False
    for r in linhas:
        if r["role"] in ("tool", "system") and not ferramentas:
            continue
        texto = r["text"] or ""
        if usado + len(texto) > limite:
            texto = texto[: max(limite - usado, 0)] + "\n… (truncado)"
            truncado = True
        usado += len(texto)
        msgs.append({"idx": r["idx"], "papel": r["role"], "quando": r["ts"], "texto": texto})
        if truncado:
            break
    d = dict(cv)
    return {"id": d.get("id"), "titulo": d.get("title"), "conta": d.get("account"),
            "criada": d.get("create_time"), "atualizada": d.get("update_time"),
            "modelo": d.get("model"), "projeto": d.get("gizmo"),
            "mensagens": msgs, "truncado": truncado,
            "link_local": f"http://127.0.0.1:8765/#/c/{cid}"}


def t_projetos(args, escopo):
    conta = _esc(escopo) or (args.get("conta") or "").strip()
    saida = []
    for p in sorted(BASE.glob("projects-*.json")):
        acc = p.stem.replace("projects-", "")
        if conta and acc != conta:
            continue
        try:
            dados = json.loads(p.read_text())
        except Exception:
            continue
        for it in (dados.get("items") or []):
            saida.append({"id": it.get("id"), "nome": it.get("name") or it.get("title"),
                          "conta": acc, "arquivos": len(it.get("files") or [])})
    saida.sort(key=lambda x: (x["nome"] or "").lower())
    return {"total": len(saida), "projetos": saida}


def t_projeto(args, escopo):
    pid = (args.get("id") or "").strip()
    conta = _esc(escopo) or (args.get("conta") or "").strip()
    achado = None
    for p in sorted(BASE.glob("projects-*.json")):
        acc = p.stem.replace("projects-", "")
        if conta and acc != conta:
            continue
        try:
            for it in (json.loads(p.read_text()).get("items") or []):
                if it.get("id") == pid:
                    achado = (acc, it); break
        except Exception:
            continue
        if achado:
            break
    if not achado:
        return {"erro": f"projeto {pid} não encontrado"}
    acc, it = achado
    con = db()
    try:
        convs = [dict(r) for r in con.execute(
            "SELECT id, title, create_time, update_time, n_msg FROM conv "
            "WHERE gizmo = ? ORDER BY update_time DESC LIMIT 200", (pid,))]
    finally:
        con.close()
    arquivos = [{"nome": f.get("name") or f.get("file_name") or f.get("id"),
                 "tamanho": f.get("size")} for f in (it.get("files") or [])]
    return {"id": pid, "nome": it.get("name") or it.get("title"), "conta": acc,
            "conversas": convs, "arquivos": arquivos}


def t_sensiveis(args, escopo):
    tipo = (args.get("tipo") or "").strip()
    conta = _esc(escopo) or (args.get("conta") or "").strip()
    limite = min(int(args.get("limite") or 20), 100)
    cond, arg = [], []
    if tipo:
        cond.append("kind = ?"); arg.append(tipo)
    if conta:
        cond.append("account = ?"); arg.append(conta)
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    con = db()
    try:
        if args.get("por_conversa"):
            linhas = con.execute(
                f"SELECT kind, value, COUNT(DISTINCT conv_id) n_conv, COUNT(*) n "
                f"FROM pii {where} GROUP BY kind, value ORDER BY n_conv DESC LIMIT ?",
                (*arg, limite)).fetchall()
            return {"itens": [dict(r) for r in linhas]}
        resumo = con.execute(
            f"SELECT kind, COUNT(*) achados, COUNT(DISTINCT conv_id) conversas "
            f"FROM pii {where} GROUP BY kind ORDER BY achados DESC", arg).fetchall()
        return {"tipos": [dict(r) for r in resumo],
                "dica": "use por_conversa=true para ver os valores repetidos"}
    finally:
        con.close()


def t_exportar(args, escopo):
    cid = (args.get("id") or "").strip()
    if not cid:
        return {"erro": "informe 'id'"}
    ok, msg = pertence(cid, escopo)
    if not ok:
        return {"erro": msg}
    import export as ex
    acc = dono(cid, escopo)
    nome, bruto = ex.conv_md_bytes(cid, acc)
    if not bruto:
        return {"erro": "conversa não encontrada"}
    texto, truncado = corta(bruto.decode("utf-8", "replace"))
    con = db()
    try:
        titulo = con.execute("SELECT title FROM conv WHERE id = ?", (cid,)).fetchone()["title"]
    finally:
        con.close()
    return {"id": cid, "titulo": titulo, "arquivo": nome, "truncado": truncado,
            "markdown": texto}


def t_anexos(args, escopo):
    cid = (args.get("id") or "").strip()
    if not cid:
        return {"erro": "informe 'id'"}
    ok, msg = pertence(cid, escopo)
    if not ok:
        return {"erro": msg}
    import files as fm
    acc = dono(cid, escopo)
    itens = []
    for e in fm.conv_files(acc, cid):
        itens.append({"nome": e.get("name"), "tipo": e.get("mime"),
                      "local": bool(e.get("available")), "indisponivel": bool(e.get("gone")),
                      "arquivo": str(fm.local_file(acc, e["file_id"]) or "")})
    return {"total": len(itens), "anexos": itens}


FERRAMENTAS = [
    ("arquivo_estatisticas",
     "Resumo do acervo: conversas, mensagens, período, projetos, anexos e dados sensíveis.",
     {"type": "object", "properties": {}}, t_estatisticas),
    ("buscar_conversas",
     "Busca full-text nas mensagens (FTS5, sem acento, com prefixo) e devolve conversas "
     "com um trecho destacado entre « ».",
     {"type": "object",
      "properties": {"texto": {"type": "string"},
                     "conta": {"type": "string", "description": "ignorado quando o MCP já está preso a uma conta"},
                     "limite": {"type": "integer"}},
      "required": ["texto"]}, t_buscar),
    ("listar_conversas",
     "Lista conversas por data, com filtro opcional de projeto.",
     {"type": "object",
      "properties": {"conta": {"type": "string"}, "projeto": {"type": "string"},
                     "ordem": {"type": "string", "enum": ["recentes", "antigas", "criadas"]},
                     "limite": {"type": "integer"}, "offset": {"type": "integer"}}}, t_listar),
    ("ler_conversa",
     "Lê a conversa inteira (papéis, datas, texto).",
     {"type": "object",
      "properties": {"id": {"type": "string"},
                     "incluir_ferramentas": {"type": "boolean"},
                     "max_caracteres": {"type": "integer"}},
      "required": ["id"]}, t_ler),
    ("listar_projetos", "Lista os projetos (pastas) do ChatGPT.",
     {"type": "object", "properties": {"conta": {"type": "string"}}}, t_projetos),
    ("ler_projeto", "Conversas e arquivos de um projeto.",
     {"type": "object", "properties": {"id": {"type": "string"}, "conta": {"type": "string"}},
      "required": ["id"]}, t_projeto),
    ("dados_sensiveis",
     "CPF, CNPJ, e-mail, telefone, CEP, senha e cartão do acervo, por tipo ou por valor repetido.",
     {"type": "object",
      "properties": {"tipo": {"type": "string", "enum": ["cpf", "cnpj", "email", "telefone",
                                                        "cep", "senha", "cartao"]},
                     "conta": {"type": "string"}, "por_conversa": {"type": "boolean"},
                     "limite": {"type": "integer"}}}, t_sensiveis),
    ("exportar_markdown", "Conversa em Markdown, como o botão `exportar .md`.",
     {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}, t_exportar),
    ("listar_anexos", "Anexos da conversa e caminho local quando já baixado.",
     {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}, t_anexos),
]


def chamar(nome, args, escopo=None):
    for n, _d, _s, fn in FERRAMENTAS:
        if n == nome:
            try:
                return fn(args or {}, escopo)
            except Exception as e:
                return {"erro": f"{type(e).__name__}: {e}"}
    return {"erro": f"ferramenta desconhecida: {nome}"}


def lista_ferramentas():
    return [{"name": n, "description": d, "inputSchema": s} for n, d, s, _ in FERRAMENTAS]


def tratar(msg, escopo=None):
    """Processa uma mensagem JSON-RPC e devolve a resposta (ou None)."""
    metodo = msg.get("method")
    i = msg.get("id")
    params = msg.get("params") or {}
    if metodo == "initialize":
        info = {"protocolVersion": params.get("protocolVersion") or PROTOCOLO,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "chatgpt-explorer", "version": "1.1.0"},
                "instructions": "Acervo local e SOMENTE LEITURA das conversas do ChatGPT. "
                                "Não existe ferramenta para criar, editar ou apagar nada."}
        if escopo:
            info["serverInfo"]["name"] = f"chatgpt-explorer ({escopo[:8]})"
            info["instructions"] += f" Esta instância atende apenas a conta {escopo}."
        return {"jsonrpc": "2.0", "id": i, "result": info}
    if metodo in ("notifications/initialized", "initialized"):
        return None
    if metodo == "ping":
        return {"jsonrpc": "2.0", "id": i, "result": {}}
    if metodo == "tools/list":
        return {"jsonrpc": "2.0", "id": i, "result": {"tools": lista_ferramentas()}}
    if metodo == "tools/call":
        saida = chamar(params.get("name"), params.get("arguments") or {}, escopo)
        erro = isinstance(saida, dict) and saida.get("erro")
        return {"jsonrpc": "2.0", "id": i,
                "result": {"content": [{"type": "text",
                                        "text": json.dumps(saida, ensure_ascii=False, indent=2)}],
                           "isError": bool(erro)}}
    if metodo in ("resources/list", "prompts/list"):
        chave = "resources" if metodo.startswith("resources") else "prompts"
        return {"jsonrpc": "2.0", "id": i, "result": {chave: []}}
    if i is None:
        return None
    return {"jsonrpc": "2.0", "id": i,
            "error": {"code": -32601, "message": f"método não suportado: {metodo}"}}

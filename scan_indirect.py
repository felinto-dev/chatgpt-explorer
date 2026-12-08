#!/usr/bin/env python3
"""Varre as mensagens do usuário atrás de referências indiretas ao parceiro.

Não depende de palavras-chave específicas: pontua coocorrência de
pronome de terceira pessoa com sinais de intimidade, conflito, convivência etc.
Uso:  python3 scan_indirect.py [--min 2] [--top 40]
"""
import sqlite3, pathlib, re, sys, argparse

BASE = pathlib.Path.home() / ".local/share/chatgpt-archive"
DB = BASE / "chatgpt.db"

CUE = {
    "ele":      r"\b(ele|dele|nele)\b",
    "intim":    r"\b(cama|dormi|dormir|dormimos|abraç|beij|carinho|colo)\b",
    "conflito": r"\b(briga|brigou|brigamos|ciúme|ciume|discussão|discutimos|gritou|irritou)\b",
    "casa":     r"\b(morar|mora com|em casa|minha casa|casa dele|apartamento)\b",
    "social":   r"\b(mãe dele|família dele|amigos dele|irmã dele|aniversário dele)\b",
    "afeto":    r"\b(eu amo|meu amor|apaixonad|gosto muito dele|quero bem)\b",
    "rotina":   r"\b(fim de semana|sábado|domingo|jantar|almoç|viajamos|viagem juntos)\b",
}
STRONG = {"intim", "conflito", "social", "afeto"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min", type=int, default=2, help="mínimo de sinais")
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--out", default=str(BASE / "indirect_scan.txt"))
    a = ap.parse_args()

    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute("""SELECT cv.title, cv.create_time, m.conv_id, m.text
                          FROM msg m JOIN conv cv ON cv.id = m.conv_id
                          WHERE m.role = 'user'""").fetchall()
    hits = []
    for r in rows:
        t = r["text"] or ""
        if len(t) < 60:
            continue
        found = {k for k, p in CUE.items() if re.search(p, t, re.I)}
        if "ele" in found and (found & STRONG) and len(found) >= a.min:
            hits.append((len(found), r["title"], r["create_time"][:10], t.strip()))
    hits.sort(key=lambda x: -x[0])

    lines = [f"mensagens de usuário analisadas: {len(rows)}",
             f"candidatas com {a.min}+ sinais: {len(hits)}", ""]
    seen = set()
    shown = 0
    for score, title, date, text in hits:
        k = re.sub(r"\W+", "", text.lower())[:120]
        if k in seen:
            continue
        seen.add(k)
        shown += 1
        if shown > a.top:
            break
        lines.append(f"[{score} sinais | {date} | {title}]")
        lines.append("  " + text[:600].replace("\n", " "))
        lines.append("")
    out = "\n".join(lines)
    pathlib.Path(a.out).write_text(out)
    print(out)


if __name__ == "__main__":
    main()

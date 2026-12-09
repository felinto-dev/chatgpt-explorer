#!/usr/bin/env python3
"""Downloads the pending attachments of every account, in bounded rounds.

Somente GET. Trava própria para não sobrepor rodadas.
"""
import json
import os
import sys
import time

import accounts
import files

BASE = files.BASE
LOCK = BASE / "files.lock"
LOG = BASE / "files.log"

MAX_PER_ROUND = int(os.environ.get("FILES_MAX", "40"))
PAUSA = float(os.environ.get("FILES_PAUSE", "1.2"))      # between files
BUDGET_S = int(os.environ.get("FILES_BUDGET", "300"))


def log(msg):
    linha = time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg
    print(linha, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(linha + "\n")
    except Exception:
        pass


def _lock():
    for _ in range(2):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                pid = int(LOCK.read_text().strip())
                os.kill(pid, 0)
            except (ValueError, ProcessLookupError, OSError):
                LOCK.unlink(missing_ok=True)
                continue
            return False
    return False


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
    except ValueError:
        return None


def rodada(max_por_conta=MAX_PER_ROUND, verbose=True):
    t0 = time.time()
    total_ok = 0
    for acc in accounts.list_accounts():
        aid = acc["id"]
        net.set_proxy(_pool_for(aid))
        if acc.get("expired"):
            continue
        files.scan_account(aid)          # manifesto sempre em dia com o raw
        pend = files.missing(aid)
        if not pend:
            continue
        st = files.stats(aid)
        if verbose:
            log(f"[{aid[:8]}] {st['local']}/{st['total']} baixados — {len(pend)} na fila")
        ok = 0
        seguidos = 0        # 403/429 em sequência: recua antes de desistir da conta
        for e in pend[:max_por_conta]:
            if time.time() - t0 > BUDGET_S:
                if verbose:
                    log(f"[{aid[:8]}] orçamento de tempo esgotado")
                return total_ok
            caminho, res = files.download(aid, e["file_id"])
            if caminho:
                ok += 1
                total_ok += 1
                seguidos = 0
            elif "429" in str(res) or "TooMany" in str(res) or "throttle" in str(res):
                seguidos += 1
                espera = min(60, 5 * seguidos)
                if verbose:
                    log(f"[{aid[:8]}] ritmo limitado — recuando {espera}s")
                if seguidos >= 4:
                    log(f"[{aid[:8]}] limite persistente — pulando para a próxima conta")
                    break
                time.sleep(espera)
                continue
            else:
                seguidos = 0
                if verbose:
                    log(f"[{aid[:8]}] falhou {e['file_id'][:24]}: {res}")
            time.sleep(PAUSA)
        st = files.stats(aid)
        log(f"[{aid[:8]}] +{ok} anexos — {st['local']}/{st['total']} "
            f"({st['bytes']/1048576:.1f} MB)")
    return total_ok


def main():
    if not _lock():
        log("rodada anterior ainda em andamento — pulando")
        return
    try:
        n = rodada()
        if n:
            log(f"rodada concluída: {n} anexos")
    finally:
        try:
            LOCK.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    main()

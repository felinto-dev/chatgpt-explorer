#!/usr/bin/env python3
"""Attachments of the archive: discovery, download and manifest.

Somente GET. O token nunca é gravado aqui — vem de accounts.get_token().
Os binários ficam em files/<account_id>/<file_id>.<ext>.
"""
import json
import mimetypes
import pathlib
import time
import urllib.error

import accounts
import net

BASE = pathlib.Path(__file__).resolve().parent
RAW = BASE / "raw"
FILES = BASE / "files"

# pointer schemes seen in the payload
SCHEMES = ("sediment://", "file-service://")

MIME_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
    "image/gif": ".gif", "application/pdf": ".pdf", "text/plain": ".txt",
    "text/csv": ".csv", "application/zip": ".zip",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}


def manifest_path(account_id):
    return BASE / f"files-manifest-{account_id}.json"


def files_dir(account_id):
    d = FILES / account_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_manifest(account_id):
    try:
        return json.loads(manifest_path(account_id).read_text())
    except Exception:
        return {}


def save_manifest(account_id, man):
    tmp = manifest_path(account_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(man, ensure_ascii=False))
    tmp.replace(manifest_path(account_id))


def _ext_for(name, mime):
    if name and "." in name:
        e = "." + name.rsplit(".", 1)[1].lower()
        if len(e) <= 6:
            return e
    return MIME_EXT.get((mime or "").lower(), ".bin")


def _file_id(ptr):
    """sediment://file_abc -> file_abc ; file-service://file-XYZ -> file-XYZ

    Há ponteiros compostos: `sediment://<conv>#file_abc#p`, onde o id real é o
    segmento que começa com file- ou file_.
    """
    resto = ""
    for s in SCHEMES:
        if ptr.startswith(s):
            resto = ptr[len(s):]
            break
    if not resto:
        return ""
    if "#" in resto:
        for pedaco in resto.split("#"):
            if pedaco.startswith(("file-", "file_")):
                return pedaco
        return ""
    return resto


def scan_account(account_id, force=False):
    """Walks the account's raw payloads and builds the attachment manifest.

    Retorna o manifesto (dict file_id -> entrada). Preserva o que já foi baixado.
    """
    man = {} if force else load_manifest(account_id)
    rawdir = RAW / account_id
    if not rawdir.exists():
        return man

    vistos = set()
    for f in rawdir.glob("*.json"):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        conv = d.get("conversation_id") or f.stem
        for node in (d.get("mapping") or {}).values():
            msg = node.get("message") or {}
            if not msg:
                continue
            mid, ts = msg.get("id"), msg.get("create_time")
            meta = msg.get("metadata") or {}
            content = msg.get("content") or {}
            author = (msg.get("author") or {}).get("name") or ""

            # 1) attachments declared in metadata (real name, mime and size)
            for a in (meta.get("attachments") or []):
                fid = a.get("id")
                if not fid:
                    continue
                if fid in vistos:
                    continue
                vistos.add(fid)
                old = man.get(fid, {})
                man[fid] = {
                    "file_id": fid,
                    "conv": conv,
                    "msg_id": mid,
                    "ts": ts,
                    "name": a.get("name") or old.get("name") or fid,
                    "mime": a.get("mime_type") or old.get("mime") or "",
                    "size": a.get("size") or old.get("size") or 0,
                    "kind": "attachment",
                    "author": author,
                    "local": old.get("local", False),
                    "gone": old.get("gone"),
                }

            # 2) pointers inside the parts (generated and uploaded images)
            for p in (content.get("parts") or []):
                if not isinstance(p, dict):
                    continue
                ptr = p.get("asset_pointer") or ""
                fid = _file_id(ptr)
                if not fid or fid in vistos:
                    continue
                vistos.add(fid)
                old = man.get(fid, {})
                kind = "dalle" if author == "dalle.text2im" else (
                    "image" if (p.get("content_type") or "").startswith("image") else "file")
                man[fid] = {
                    "file_id": fid,
                    "conv": conv,
                    "msg_id": mid,
                    "ts": ts,
                    "name": old.get("name") or fid,
                    "mime": p.get("mime_type") or old.get("mime") or "",
                    "size": old.get("size") or 0,
                    "kind": kind,
                    "author": author,
                    "local": old.get("local", False),
                    "gone": old.get("gone"),
                }

    # old composite keys (`conv#file_x`) become junk after the fix
    for k in [k for k in man if "#" in k]:
        man.pop(k, None)
    save_manifest(account_id, man)
    return man


def _headers(account_id):
    return {
        "Authorization": "Bearer " + accounts.get_token(account_id),
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": "https://chatgpt.com/",
    }


def _marcar_morto(account_id, file_id, motivo):
    """Attachment OpenAI no longer has: recorded so it stops using the queue."""
    man = load_manifest(account_id)
    e = man.get(file_id)
    if e is not None:
        e["gone"] = motivo
        save_manifest(account_id, man)


def _resolve(account_id, file_id, h, timeout):
    """GET for the download link.

    Permanent codes, all recorded as `gone`: 404/410 (blob deleted), 422 (invalid id) and
    403 `{"detail":"Forbidden"}` — old images OpenAI no longer serves for this token.
    429 keeps meaning rate limiting: it does not mark anything, it just asks for a retry.
    """
    url = f"https://chatgpt.com/backend-api/files/download/{file_id}"
    try:
        with net.open_get(url, h, timeout=timeout) as r:
            return json.loads(r.read()), None
    except urllib.error.HTTPError as e:
        if e.code in (403, 404, 410, 422):
            _marcar_morto(account_id, file_id, f"http{e.code}")
            return None, f"indisponivel:HTTP{e.code}"
        return None, f"resolve:HTTP{e.code}"
    except Exception as e:
        return None, f"resolve:{type(e).__name__}"


def download(account_id, file_id, h=None, timeout=120):
    """Downloads one attachment. Returns (path, bytes) or (None, reason)."""
    h = h or _headers(account_id)
    info, erro = _resolve(account_id, file_id, h, 60)
    if erro:
        return None, erro

    if info.get("status") == "error":
        cod = info.get("error_code") or "erro"
        if cod in ("file_not_found", "not_found", "invalid_file"):
            _marcar_morto(account_id, file_id, cod)
        return None, "indisponivel:" + cod

    url = info.get("download_url")
    if not url:
        return None, "sem download_url"

    try:
        with net.open_get(url, h, timeout=timeout) as r:
            body = r.read()
    except Exception as e:
        return None, f"get:{type(e).__name__}"

    if not body:
        return None, "vazio"

    man = load_manifest(account_id)
    e = man.get(file_id, {})
    name = info.get("file_name") or e.get("name") or file_id
    mime = info.get("mime_type") or e.get("mime") or ""
    ext = _ext_for(name, mime)
    dest = files_dir(account_id) / (file_id + ext)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(body)
    tmp.replace(dest)

    e.update({"file_id": file_id, "name": name, "mime": mime, "size": len(body),
              "local": True, "file": dest.name, "fetched_at": int(time.time())})
    man[file_id] = e
    save_manifest(account_id, man)
    return dest, len(body)


def local_file(account_id, file_id):
    """Local path of an attachment already downloaded, or None."""
    e = load_manifest(account_id).get(file_id) or {}
    if not e.get("local"):
        return None
    d = files_dir(account_id)
    nome = e.get("file") or ""
    p = d / nome if nome else None
    if p is not None and p.is_file():
        return p
    # older manifest entries have local=true but no `file`: fall back to <file_id>.*
    prefix = file_id + "."
    for cand in d.iterdir():
        if cand.name.startswith(prefix) and cand.is_file():
            return cand
    return None


# mimetypes.guess_type returns a couple of aliases browsers dislike in <audio>
_MIME_ALIAS = {"audio/x-wav": "audio/wav", "audio/wave": "audio/wav",
               "audio/vnd.wave": "audio/wav", "audio/mp4": "audio/mp4"}


def _guess_mime(name):
    """Best-effort MIME from a file name, normalised for inline playback."""
    mime = mimetypes.guess_type(name or "")[0] or ""
    return _MIME_ALIAS.get(mime, mime)


def conv_files(account_id, conv_id):
    """Attachments of a conversation, with a local availability flag."""
    out = []
    for e in load_manifest(account_id).values():
        if e.get("conv") != conv_id:
            continue
        e = dict(e)
        if not e.get("mime"):
            # older uploads carry an empty mime: guess from the real file name
            e["mime"] = _guess_mime(e.get("name") or "")
        e["available"] = bool(local_file(account_id, e["file_id"]))
        e["gone"] = bool(e.get("gone"))
        # same ts format used in the index (ISO with seconds)
        try:
            import datetime
            e["ts_iso"] = datetime.datetime.fromtimestamp(
                float(e["ts"]), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            e["ts_iso"] = ""
        out.append(e)
    out.sort(key=lambda x: (x.get("ts") or 0, x.get("name") or ""))
    return out


def missing(account_id, limit=None):
    pend = [e for e in load_manifest(account_id).values()
            if not e.get("local") and not e.get("gone")]
    pend.sort(key=lambda x: x.get("ts") or 0)
    return pend[:limit] if limit else pend


def stats(account_id):
    man = load_manifest(account_id)
    return {"total": len(man), "local": sum(1 for e in man.values() if e.get("local")),
            "missing": sum(1 for e in man.values() if not e.get("local") and not e.get("gone")),
            "gone": sum(1 for e in man.values() if e.get("gone")),
            "bytes": sum(e.get("size") or 0 for e in man.values() if e.get("local"))}


if __name__ == "__main__":
    import sys
    aid = sys.argv[1] if len(sys.argv) > 1 else accounts.first_account()["id"]
    t0 = time.time()
    man = scan_account(aid, force=True)
    print(f"manifesto: {len(man)} anexos em {time.time()-t0:.1f}s")
    print(json.dumps(stats(aid), indent=1))

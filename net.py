"""HTTP client of the archive: GET ONLY, and ONLY to chatgpt.com.

Todo acesso à conta passa por aqui. A função `get()` recusa qualquer outra coisa:
método diferente de GET, host fora da lista, esquema que não seja https.

Isso é uma trava de código, não uma convenção: se alguém (ou eu) tentar escrever um
POST/PUT/DELETE contra a conta, o programa levanta PermissionError antes de enviar
qualquer byte.
"""
import urllib.parse
import urllib.request

ALLOWED_HOSTS = {"chatgpt.com"}
FORBIDDEN_METHODS = {"POST", "PUT", "PATCH", "DELETE", "MERGE", "TRACE", "CONNECT"}


class ReadOnlyViolation(PermissionError):
    """Attempt to break the read-only contract."""


def _check(url, method="GET"):
    u = urllib.parse.urlparse(url)
    if method.upper() != "GET":
        raise ReadOnlyViolation(f"método {method!r} bloqueado — apenas GET")
    if u.scheme != "https":
        raise ReadOnlyViolation(f"esquema {u.scheme!r} bloqueado — apenas https")
    if u.hostname not in ALLOWED_HOSTS:
        raise ReadOnlyViolation(f"host {u.hostname!r} fora da lista permitida")
    return u


def open_get(url, headers, timeout=90):
    """Opens the URL in read mode. Returns the response (use as a context manager)."""
    _check(url, "GET")
    req = urllib.request.Request(url, headers=headers, method="GET")
    # double check: the Request itself confirms the method that will be sent
    if req.get_method() != "GET":
        raise ReadOnlyViolation("Request não é GET")
    return urllib.request.urlopen(req, timeout=timeout)


def get_bytes(url, headers, timeout=90):
    with open_get(url, headers, timeout) as r:
        return r.read()

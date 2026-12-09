"""HTTP client of the archive: GET ONLY, and ONLY to chatgpt.com.

Every request to the account goes through here. `open_get()` refuses anything
else: a method other than GET, a host outside the allow-list, a scheme that is
not https.

That is a code lock, not a convention: if anything (or anyone) tries to send a
POST/PUT/DELETE to the account, the program raises PermissionError before a
single byte leaves the machine.

An optional proxy (HTTP, HTTPS or SOCKS5) can be attached per account; see
`proxy.py`. The allow-list and the GET-only rule are enforced before the proxy
is even considered, so a proxy cannot widen what this client may do.
"""
import urllib.parse
import urllib.request

import proxy as proxy_client

ALLOWED_HOSTS = {"chatgpt.com"}
FORBIDDEN_METHODS = {"POST", "PUT", "PATCH", "DELETE", "MERGE", "TRACE", "CONNECT"}

_pool = None          # proxy pool shared by the current sync round


class ReadOnlyViolation(PermissionError):
    """Attempt to break the read-only contract."""


def _check(url, method="GET"):
    u = urllib.parse.urlparse(url)
    if method.upper() != "GET":
        raise ReadOnlyViolation(f"method {method!r} blocked — GET only")
    if u.scheme != "https":
        raise ReadOnlyViolation(f"scheme {u.scheme!r} blocked — https only")
    if u.hostname not in ALLOWED_HOSTS:
        raise ReadOnlyViolation(f"host {u.hostname!r} is not in the allow-list")
    return u


def set_proxy(pool):
    """Installs the proxy pool used by the next requests (None clears it)."""
    global _pool
    _pool = pool


def current_proxy():
    return _pool


def open_get(url, headers, timeout=90, pool=None):
    """Opens the URL in read mode. Returns the response (use as a context manager)."""
    _check(url, "GET")
    ativo = pool if pool is not None else _pool
    if ativo:
        if isinstance(ativo, proxy_client.Pool):
            return ativo.open_get(url, headers, timeout)
        return proxy_client.open_get(url, headers, timeout, ativo)
    req = urllib.request.Request(url, headers=headers, method="GET")
    # double check: the Request itself confirms the method that will be sent
    if req.get_method() != "GET":
        raise ReadOnlyViolation("request is not GET")
    return urllib.request.urlopen(req, timeout=timeout)


def get_bytes(url, headers, timeout=90, pool=None):
    with open_get(url, headers, timeout, pool) as r:
        return r.read()

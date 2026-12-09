#!/usr/bin/env python3
"""Minimal proxy client with no third-party dependencies.

Supports HTTP proxies (plain or TLS) and SOCKS5/SOCKS5h, always for HTTPS
targets, which is all this app talks to. It exposes `open_get()`, which returns
an object with the same surface the rest of the code already uses: `.status`,
`.headers`, `.read()` and context-manager support.

A "pool" is just a list of proxy URLs: requests rotate through it round-robin,
which is what makes it useful against per-IP rate limits.
"""
import base64
import http.client
import itertools
import socket
import ssl
import struct
import threading
import urllib.error
import urllib.parse

DEFAULT_TIMEOUT = 45
MAX_REDIRECTS = 5
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")


class ProxyError(Exception):
    """Raised when the proxy cannot be reached or refuses the tunnel."""


def parse_proxy(url):
    """`scheme://user:pass@host:port` -> dict. Raises ValueError when malformed."""
    url = (url or "").strip()
    if not url:
        return None
    if "://" not in url:
        url = "http://" + url
    u = urllib.parse.urlsplit(url)
    scheme = u.scheme.lower()
    if scheme not in ("http", "https", "socks5", "socks5h"):
        raise ValueError(f"unsupported proxy scheme: {scheme}")
    if not u.hostname:
        raise ValueError("proxy without host")
    port = u.port or (1080 if scheme.startswith("socks") else 8080)
    return {"scheme": scheme, "host": u.hostname, "port": int(port),
            "user": urllib.parse.unquote(u.username or ""),
            "password": urllib.parse.unquote(u.password or "")}


def parse_pool(text):
    """Accepts newline/comma separated proxies; returns a list of parsed dicts."""
    if not text:
        return []
    partes = []
    for pedaco in str(text).replace(",", "\n").splitlines():
        pedaco = pedaco.strip()
        if pedaco and not pedaco.startswith("#"):
            partes.append(parse_proxy(pedaco))
    return partes


def _socks5_connect(proxy, host, port, timeout):
    """Opens a TCP socket to host:port through a SOCKS5 proxy."""
    s = socket.create_connection((proxy["host"], proxy["port"]), timeout=timeout)
    try:
        user, senha = proxy["user"], proxy["password"]
        metodos = b"\x00\x02" if user else b"\x00"
        s.sendall(b"\x05" + bytes([len(metodos)]) + metodos)
        resp = s.recv(2)
        if len(resp) < 2 or resp[0] != 5:
            raise ProxyError("SOCKS5: invalid greeting reply")
        if resp[1] == 0x02:
            u = user.encode()
            p = senha.encode()
            s.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
            auth = s.recv(2)
            if len(auth) < 2 or auth[1] != 0:
                raise ProxyError("SOCKS5: authentication failed")
        elif resp[1] != 0x00:
            raise ProxyError("SOCKS5: no acceptable authentication method")

        # socks5h resolves the name at the proxy; socks5 resolves locally
        if proxy["scheme"] == "socks5h":
            nome = host.encode()
            pedido = b"\x05\x01\x00\x03" + bytes([len(nome)]) + nome + struct.pack(">H", port)
        else:
            try:
                ip = socket.inet_aton(socket.gethostbyname(host))
                pedido = b"\x05\x01\x00\x01" + ip + struct.pack(">H", port)
            except OSError:
                nome = host.encode()
                pedido = b"\x05\x01\x00\x03" + bytes([len(nome)]) + nome + struct.pack(">H", port)
        s.sendall(pedido)
        rep = s.recv(4)
        if len(rep) < 4 or rep[1] != 0:
            raise ProxyError(f"SOCKS5: connect failed (code {rep[1] if len(rep) > 1 else '?'})")
        tipo = rep[3]
        if tipo == 0x01:
            s.recv(4)
        elif tipo == 0x03:
            n = s.recv(1)[0]
            s.recv(n)
        elif tipo == 0x04:
            s.recv(16)
        s.recv(2)   # bound port
        return s
    except Exception:
        s.close()
        raise


class _Connection(http.client.HTTPConnection):
    """HTTPConnection that skips connect() because the socket is already open."""

    def __init__(self, host, port, sock):
        super().__init__(host, port, timeout=DEFAULT_TIMEOUT)
        self.sock = sock


class Response:
    """Small urllib-like wrapper: `.status`, `.headers`, `.read()`, `.getheader()`."""

    def __init__(self, resp, conn):
        self._resp = resp
        self._conn = conn
        self.status = resp.status
        self.headers = resp.headers
        self.reason = resp.reason

    def read(self, *a):
        return self._resp.read(*a)

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def close(self):
        try:
            self._resp.close()
        finally:
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self._resp.close()
        finally:
            self._conn.close()
        return False


def _open_once(proxy, url, headers, timeout):
    """One request through one proxy, no redirect handling."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https":
        raise ProxyError("only https targets are supported through a proxy")
    host = u.hostname
    port = u.port or 443
    caminho = u.path or "/"
    if u.query:
        caminho += "?" + u.query

    ctx = ssl.create_default_context()
    if proxy["scheme"] in ("http", "https"):
        if proxy["scheme"] == "https":
            conn = http.client.HTTPSConnection(proxy["host"], proxy["port"], timeout=timeout,
                                               context=ctx)
        else:
            conn = http.client.HTTPConnection(proxy["host"], proxy["port"], timeout=timeout)
        conn.set_tunnel(host, port)
        try:
            conn.connect()
            if proxy["scheme"] == "http":
                # CONNECT over plain TCP: wrap the tunnelled socket in TLS to the target
                conn.sock = ctx.wrap_socket(conn.sock, server_hostname=host)
            if proxy["user"]:
                auth = base64.b64encode(
                    f"{proxy['user']}:{proxy['password']}".encode()).decode()
                headers = dict(headers)
                headers["Proxy-Authorization"] = "Basic " + auth
        except Exception as e:
            conn.close()
            raise ProxyError(f"proxy refused the tunnel: {type(e).__name__}: {e}") from e
    else:
        sock = _socks5_connect(proxy, host, port, timeout)
        try:
            tls = ctx.wrap_socket(sock, server_hostname=host)
        except Exception as e:
            sock.close()
            raise ProxyError(f"TLS through SOCKS5 failed: {type(e).__name__}") from e
        conn = _Connection(host, port, tls)

    h = {"Host": host, "User-Agent": USER_AGENT, "Accept": "*/*",
         "Accept-Encoding": "identity", "Connection": "close"}
    h.update({k: v for k, v in (headers or {}).items() if k.lower() != "host"})
    try:
        conn.request("GET", caminho, headers=h)
        resp = conn.getresponse()
    except Exception as e:
        conn.close()
        raise ProxyError(f"request through proxy failed: {type(e).__name__}: {e}") from e
    if resp.status >= 400:
        # mimic urllib, so callers keep handling HTTPError (429, 404, 403…)
        raise urllib.error.HTTPError(url, resp.status, resp.reason, resp.headers,
                                     Response(resp, conn))
    return Response(resp, conn)


def open_get(url, headers=None, timeout=DEFAULT_TIMEOUT, proxy=None):
    """GET through a proxy (or a pool of them), following redirects."""
    proxios = proxy if isinstance(proxy, (list, tuple)) else ([proxy] if proxy else [])
    if not proxios:
        raise ProxyError("no proxy configured")
    alvo = url
    for _ in range(MAX_REDIRECTS + 1):
        ultimo_erro = None
        for p in proxios:                 # try each proxy before giving up
            try:
                resp = _open_once(p, alvo, headers, timeout)
            except ProxyError as e:
                ultimo_erro = e
                continue
            if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
                novo = urllib.parse.urljoin(alvo, resp.getheader("Location"))
                resp._resp.close(); resp._conn.close()
                alvo = novo
                break
            return resp
        else:
            raise ultimo_erro or ProxyError("all proxies failed")
    raise ProxyError("too many redirects")


class Pool:
    """Round-robin over a list of proxies, thread-safe."""

    def __init__(self, proxies):
        self.proxies = [p for p in (proxies or []) if p]
        self._lock = threading.Lock()
        self._cycle = itertools.cycle(range(len(self.proxies))) if self.proxies else None

    def __bool__(self):
        return bool(self.proxies)

    def __len__(self):
        return len(self.proxies)

    def next(self):
        if not self.proxies:
            return None
        with self._lock:
            return self.proxies[next(self._cycle)]

    def open_get(self, url, headers=None, timeout=DEFAULT_TIMEOUT):
        if not self.proxies:
            raise ProxyError("no proxy configured")
        if len(self.proxies) == 1:
            return open_get(url, headers, timeout, self.proxies)
        # rotate: start at the next proxy, fall back to the others
        inicio = self.proxies.index(self.next())
        ordem = self.proxies[inicio:] + self.proxies[:inicio]
        return open_get(url, headers, timeout, ordem)

    def describe(self):
        return [f"{p['scheme']}://{p['host']}:{p['port']}" for p in self.proxies]

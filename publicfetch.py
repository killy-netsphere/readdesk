"""publicfetch -- open an http(s) URL only if EVERY hop lands on a public address.

This program fetches pages for the person running it, at addresses that come from links they paste
and from posts strangers wrote. Without a check, "read this page" is one redirect away from a GET to
the router, a NAS or a cloud metadata address on the reader's own network.

WHERE THE CHECK IS
    At CONNECT time, on the address being connected to: not on the URL string, and not by resolving
    the name and then letting urllib resolve it again (the DNS-rebinding hole). The name is resolved
    ONCE per connection, EVERY address it returned must be public, and the socket connects to one of
    those checked addresses. A redirect opens a new connection through the same code.

WHAT ELSE THE OPENER REFUSES
    It has http and https handlers only: no file:, ftp: or data:, and no proxy (with a proxy the
    address connected to would be the proxy's, and the check would be checking the wrong thing).

Standard library only.
"""
import http.client
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request

_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class NonPublicAddress(OSError):
    """The name resolves to, or the URL names, an address that is not on the public internet."""


def is_public_ip(ip) -> bool:
    """True only for a globally routable address. An IPv6 address that carries an IPv4 one inside
    it (mapped, 6to4, NAT64) is judged by the address inside: ::ffff:10.0.0.1 is 10.0.0.1."""
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return is_public_ip(inner)
    # is_global is False for private, loopback, link-local (169.254.169.254, the metadata
    # address), carrier NAT (100.64/10), multicast, reserved and unspecified.
    return bool(ip.is_global)


# Module-level so the tests can stand in for DNS and for "public" without a public network.
_resolve = socket.getaddrinfo
_is_public = is_public_ip


def connect_public(host, port, timeout=None):
    """A connected TCP socket to `host`, or NonPublicAddress. Resolves once; connects only to an
    address it has just checked."""
    infos = _resolve(host, port, type=socket.SOCK_STREAM)
    checked = []
    for family, kind, proto, _, sockaddr in infos:
        try:
            ip = ipaddress.ip_address(str(sockaddr[0]).split("%")[0])
        except ValueError:
            raise NonPublicAddress(f"{host} resolved to something that is not an address") from None
        if not _is_public(ip):
            raise NonPublicAddress(f"{host} resolves to {ip}, which is not a public address")
        checked.append((family, kind, proto, sockaddr))
    if not checked:
        raise NonPublicAddress(f"{host} did not resolve")
    last = None
    for family, kind, proto, sockaddr in checked:
        s = socket.socket(family, kind, proto)
        try:
            if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                s.settimeout(timeout)
            s.connect(sockaddr)
            return s
        except OSError as e:
            last = e
            s.close()
    raise last


class _HTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = connect_public(self.host, self.port, self.timeout)


class _HTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        # The certificate is still checked against the NAME: only the address is pinned.
        sock = connect_public(self.host, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTPConnection, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPSConnection, req, context=self._context)


def _opener():
    o = urllib.request.OpenerDirector()
    for h in (urllib.request.UnknownHandler(), _HTTPHandler(), _HTTPSHandler(),
              urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPRedirectHandler(),
              urllib.request.HTTPErrorProcessor()):
        o.add_handler(h)
    return o


_OPENER = _opener()


def open_public(req, timeout=None):
    """urllib.request.urlopen for the public web only. Raises what urlopen raises; a refusal
    arrives as URLError whose .reason is a NonPublicAddress (see refused())."""
    return _OPENER.open(req, timeout=timeout)


def refused(exc) -> bool:
    return isinstance(exc, NonPublicAddress) or isinstance(getattr(exc, "reason", None), NonPublicAddress)


# ---- pictures (2026-12-03, for the forum desk: a post's photo, for a member model that sees) ----
# NOT a general downloader. https only, a short list of hosts, no redirect off that list, a size cap,
# and the bytes must BE one of four raster formats by their own first bytes: the server's Content-Type
# is not believed. What this cannot do: prove the picture is harmless to the program that decodes it.
IMAGE_HOSTS = frozenset({"pbs.twimg.com"})
IMAGE_MAX = 6 << 20


def image_kind(b: bytes):
    """The media type the bytes themselves say they are, or None. SVG, HTML and anything else: None."""
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    return None


def _image_url_ok(url, hosts, schemes):
    try:
        u = urllib.parse.urlsplit(str(url))
        port = u.port
    except ValueError:
        return False
    return (u.scheme in schemes and (u.hostname or "").lower() in hosts and not u.username and not u.password
            and (port is None or schemes != ("https",) or port == 443))


def read_image(url, hosts=IMAGE_HOSTS, max_bytes=IMAGE_MAX, timeout=20, schemes=("https",)):
    """(media type, bytes) of one picture, or ValueError with the reason. `schemes` exists for the tests."""
    if not _image_url_ok(url, hosts, schemes):
        raise ValueError("not a picture address this tool reads (https, hosts: " + ", ".join(sorted(hosts)) + ")")
    req = urllib.request.Request(str(url), headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) readdesk-image/0.1",
                                                    "Accept": "image/jpeg,image/png,image/webp,image/gif"})
    try:
        with open_public(req, timeout=timeout) as r:
            if not _image_url_ok(r.geturl(), hosts, schemes):
                raise ValueError("the address redirected off the allowed hosts")
            data = r.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        raise ValueError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        raise ValueError("refused: not a public address" if refused(e) else f"could not connect ({type(e).__name__})") from None
    if len(data) > max_bytes:
        raise ValueError(f"larger than {max_bytes >> 20} MB")
    kind = image_kind(data)
    if kind is None:
        raise ValueError("the bytes are not a JPEG, PNG, GIF or WebP picture")
    return kind, data

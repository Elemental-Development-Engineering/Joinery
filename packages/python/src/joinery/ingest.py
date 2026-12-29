"""Explicit public HTTPS ingestion. Saved links and parsed metadata are inert."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from html.parser import HTMLParser
from http.client import HTTPSConnection
from urllib.parse import urljoin, urlsplit

from joinery.auth import require_scopes
from joinery.contracts.actor import Actor


def save_link(url: str) -> str:
    if (
        len(url) > 4096
        or not url.isascii()
        or any(ord(c) <= 32 or ord(c) == 127 for c in url)
        or "\\" in url
    ):
        raise ValueError("Invalid URL")
    parts = urlsplit(url)
    if (
        parts.scheme not in ("https", "http")
        or not parts.hostname
        or parts.port not in (None, 443 if parts.scheme == "https" else 80)
        or parts.username is not None
        or "%" in parts.netloc
    ):
        raise ValueError("Expected an HTTP(S) link")
    return url


def _public(host: str) -> str:
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for entry in addresses:
        addr = ipaddress.ip_address(str(entry[4][0]))
        if (
            not addr.is_global
            or addr.is_multicast
            or addr.is_reserved
            or (
                isinstance(addr, ipaddress.IPv6Address)
                and (
                    addr.ipv4_mapped
                    or addr.sixtofour
                    or addr.teredo
                    or addr in ipaddress.ip_network("64:ff9b::/96")
                )
            )
        ):
            raise ValueError("Non-public address")
    if not addresses:
        raise ValueError("No public address")
    return str(addresses[0][4][0])


class _Pinned(HTTPSConnection):
    def connect(self) -> None:
        address = _public(self.host)
        raw = socket.socket(
            socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM
        )
        try:
            raw.settimeout(5)
            raw.connect((address, 443))
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _fetch(actor: Actor, url: str, enabled: bool, limit: int) -> bytes:
    require_scopes(actor, ("links:fetch",))
    if not enabled:
        raise PermissionError("Outbound requests disabled")
    for _ in range(4):
        target = urlsplit(save_link(url))
        assert target.hostname
        if target.scheme != "https":
            raise ValueError("HTTPS required")
        try:
            socket.inet_aton(target.hostname)
        except OSError:
            if (
                ":" in target.hostname
                or "." not in target.hostname
                or target.hostname.endswith(".local")
            ):
                raise ValueError("Expected a public DNS hostname") from None
        else:
            raise ValueError("Literal addresses disabled")
        conn = _Pinned(target.hostname, 443, timeout=5)
        try:
            path = target.path or "/"
            if target.query:
                path += "?" + target.query
            conn.request("GET", path, headers={"Connection": "close"})
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        raise ValueError("No redirect URL")
                    url = urljoin(url, location)
                    continue
                if (
                    response.status != 200
                    or response.getheader("Content-Encoding", "identity") != "identity"
                ):
                    raise ValueError("Unsupported response")
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise ValueError("Oversized response")
                return data
        finally:
            conn.close()
    raise ValueError("Too many redirects")


class _Graph(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.values = {"trust": "untrusted"}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            fields = dict(attrs)
            key = fields.get("property")
            if key in ("og:title", "og:description", "og:image"):
                self.values[key] = (fields.get("content") or "")[:512]


def fetch_link_metadata(actor: Actor, url: str, *, enabled: bool = False) -> dict[str, str]:
    parser = _Graph()
    parser.feed(_fetch(actor, url, enabled, 256 * 1024).decode("utf-8", "replace"))
    parser.close()
    return parser.values


def import_remote_image(actor: Actor, url: str, *, enabled: bool = False) -> dict[str, bytes]:
    from joinery.images import MAX_UPLOAD, normalize

    return normalize([_fetch(actor, url, enabled, MAX_UPLOAD)])

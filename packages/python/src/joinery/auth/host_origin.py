"""Strict Host, Origin, and reverse-proxy header validation helpers.

Authoritative trust boundary: run ASGI servers (e.g. Uvicorn) with
``--no-proxy-headers`` so forwarded headers are evaluated strictly here.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

__all__ = [
    "HostPolicy",
    "effective_host_and_scheme",
    "is_trusted_proxy",
    "origin_matches",
    "parse_host_header",
]

_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_ASCII_DIGITS_RE = re.compile(r"^[0-9]+$")


def parse_host_header(raw_host: str) -> tuple[str, int | None] | None:
    """Strictly parse an HTTP Host authority into ``(bare_host, port)`` or ``None``."""
    value = raw_host.strip().lower()
    if not value or len(value) > 255:
        return None
    if any(
        ord(ch) <= 32 or ord(ch) == 127 or ch in ("/", "\\", "@", "?", "#", ",") for ch in value
    ):
        return None

    port: int | None = None
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return None
        ip_text = value[1:end]
        try:
            ipaddress.IPv6Address(ip_text)
        except ValueError:
            return None
        rest = value[end + 1 :]
        if rest:
            if not rest.startswith(":") or not _ASCII_DIGITS_RE.fullmatch(rest[1:]):
                return None
            port = int(rest[1:])
        host = f"[{ip_text}]"
    else:
        if ":" in value:
            host_part, port_part = value.rsplit(":", 1)
            if ":" in host_part or not _ASCII_DIGITS_RE.fullmatch(port_part):
                return None
            port = int(port_part)
            host = host_part
        else:
            host = value
        if not host:
            return None
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            labels = host.split(".")
            if not all(_LABEL_RE.fullmatch(lbl) for lbl in labels):
                return None

    if port is not None and not (1 <= port <= 65535):
        return None
    return host, port


def is_trusted_proxy(client_ip: str | None, trusted_proxies: Iterable[str]) -> bool:
    if not client_ip:
        return False
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for entry in trusted_proxies:
        try:
            if "/" in entry:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def _single_header(
    raw_headers: Sequence[tuple[bytes, bytes]], name: bytes
) -> tuple[bool, str | None]:
    """Return ``(ambiguous, value)`` for case-insensitive raw ASGI headers."""
    values = [v.decode("latin-1").strip() for k, v in raw_headers if k.lower() == name]
    if len(values) > 1:
        return True, None
    return False, (values[0] if values else None)


def effective_host_and_scheme(
    headers: Sequence[tuple[bytes, bytes]] | dict[str, str],
    *,
    client_ip: str | None,
    default_scheme: str = "http",
    trusted_proxies: Iterable[str] = (),
) -> tuple[str | None, str | None]:
    """Resolve effective ``(host, scheme)``, returning ``(None, None)`` on ambiguous headers."""
    if isinstance(headers, dict):
        raw_pairs: list[tuple[bytes, bytes]] = [
            (k.encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()
        ]
    else:
        raw_pairs = list(headers)

    amb_host, host_val = _single_header(raw_pairs, b"host")
    if amb_host or host_val is None:
        return None, None
    scheme = default_scheme.lower()
    if scheme not in ("http", "https"):
        return None, None

    if is_trusted_proxy(client_ip, trusted_proxies):
        amb_fh, fwd_host = _single_header(raw_pairs, b"x-forwarded-host")
        amb_fp, fwd_proto = _single_header(raw_pairs, b"x-forwarded-proto")
        if amb_fh or amb_fp:
            return None, None
        if fwd_host is not None:
            if "," in fwd_host:
                return None, None
            host_val = fwd_host
        if fwd_proto is not None:
            proto = fwd_proto.lower()
            if proto not in ("http", "https"):
                return None, None
            scheme = proto

    parsed = parse_host_header(host_val)
    if parsed is None:
        return None, None
    return host_val.strip().lower(), scheme


@dataclass(frozen=True, slots=True)
class HostPolicy:
    """Strict allowlist for incoming Host and Origin headers."""

    allowed_hosts: frozenset[str] = frozenset({"localhost", "127.0.0.1", "[::1]", "testserver"})
    trusted_proxies: frozenset[str] = frozenset()

    def host_allowed(self, raw_host: str | None) -> bool:
        if not raw_host:
            return False
        parsed = parse_host_header(raw_host)
        if parsed is None:
            return False
        bare, _port = parsed
        return bare in self.allowed_hosts


def origin_matches(
    origin: str | None,
    expected_host: str | None,
    expected_scheme: str | None,
) -> bool:
    """Check that ``Origin`` strictly matches the effective request scheme and host."""
    if not origin or not expected_host or not expected_scheme:
        return False
    if "," in origin or any(ord(ch) <= 32 or ord(ch) == 127 for ch in origin):
        return False
    try:
        parsed = urlsplit(origin.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    if parse_host_header(parsed.netloc) is None:
        return False
    if parsed.scheme.lower() != expected_scheme.lower():
        return False
    return parsed.netloc.lower() == expected_host.lower()

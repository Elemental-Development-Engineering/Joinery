"""Trusted Host, Origin, and reverse-proxy validation helpers."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

__all__ = [
    "HostPolicy",
    "effective_host_and_scheme",
    "is_trusted_proxy",
    "origin_matches",
]


def _normalize_host(value: str) -> str:
    host = value.strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.split(":", 1)[0]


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


def effective_host_and_scheme(
    headers: Mapping[str, str],
    *,
    client_ip: str | None,
    default_scheme: str = "http",
    trusted_proxies: Iterable[str] = (),
) -> tuple[str, str]:
    """Resolve host and scheme, honoring forwarded headers only from trusted proxies."""
    raw_host = headers.get("host", "")
    scheme = default_scheme
    if is_trusted_proxy(client_ip, trusted_proxies):
        fwd_host = headers.get("x-forwarded-host", "").split(",", 1)[0].strip()
        fwd_proto = headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        if fwd_host:
            raw_host = fwd_host
        if fwd_proto in ("http", "https"):
            scheme = fwd_proto
    return raw_host.strip().lower(), scheme


@dataclass(frozen=True, slots=True)
class HostPolicy:
    """Strict allowlist for incoming Host and Origin headers."""

    allowed_hosts: frozenset[str] = frozenset({"localhost", "127.0.0.1", "[::1]", "testserver"})
    trusted_proxies: frozenset[str] = frozenset()

    def host_allowed(self, raw_host: str) -> bool:
        if not raw_host:
            return False
        if any(ch in raw_host for ch in (" ", "\t", "\r", "\n", "/", "@", "\\")):
            return False
        bare = _normalize_host(raw_host)
        return bare in self.allowed_hosts


def origin_matches(
    origin: str | None,
    expected_host: str,
    expected_scheme: str,
) -> bool:
    """Check that ``Origin`` matches the effective request scheme and host."""
    if not origin:
        return False
    parsed = urlsplit(origin.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    if parsed.scheme.lower() != expected_scheme.lower():
        return False
    return parsed.netloc.lower() == expected_host.lower()

"""Outbound URL guard shared by ``research.fetch``, tenant LLM endpoints and git sources.

A URL passes when it is http(s), carries no credentials, and every DNS answer
for its host is a public address (private, loopback, link-local, multicast,
reserved and unspecified ranges are refused). ``allow_private=True`` admits
loopback and private (RFC 1918 / ULA) hosts — for operators running a local
model server — but link-local (incl. cloud metadata 169.254.169.254),
multicast, reserved and unspecified addresses stay refused.

Known limit: the check and the later connection resolve separately (DNS
rebinding). Run behind an egress policy if that matters for your deployment.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

IP = ipaddress.IPv4Address | ipaddress.IPv6Address


class BlockedURL(ValueError):
    pass


def _unmap(ip: IP) -> IP:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


# Cloud metadata endpoints that are not link-local (IPv6 ULA / CGNAT forms).
_METADATA = {ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("100.100.100.200")}


def ip_ok(ip: IP, *, allow_private: bool = False) -> bool:
    ip = _unmap(ip)
    if ip in _METADATA or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    if allow_private and (ip.is_loopback or ip.is_private):
        return True
    return not (
        ip.is_private or ip.is_loopback or ip.is_reserved or not ip.is_global
    )


def check_url(url: str, *, allow_private: bool = False, exempt_hosts: tuple[str, ...] = ()) -> None:
    """Raise BlockedURL unless ``url`` is http(s) to an allowed host."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedURL(f"only http/https URLs are allowed (got {parts.scheme or 'none'!r})")
    host = parts.hostname
    if not host:
        raise BlockedURL("URL has no host")
    if parts.username or parts.password:
        raise BlockedURL("URLs with credentials are not allowed")
    if host in exempt_hosts:
        return
    try:
        port = parts.port
    except ValueError as e:
        raise BlockedURL("URL has an invalid port") from e
    check_host(host, port or 443, allow_private=allow_private)


def check_host(host: str, port: int, *, allow_private: bool = False) -> None:
    """Raise BlockedURL unless every address ``host`` resolves to is allowed."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise BlockedURL(f"cannot resolve host {host!r}") from e
    addrs = {ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos}
    if not addrs or not all(ip_ok(a, allow_private=allow_private) for a in addrs):
        raise BlockedURL(f"host {host!r} resolves to a private or reserved address")

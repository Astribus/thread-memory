"""Outgoing requests to addresses a person typed (a Canvas address, a calendar feed) must reach the public
internet only, never the server's own network (SSRF). Check before connecting; callers that can also check
the connected address (the calendar feed and syllabus downloads) do, to defeat DNS rebinding."""

import ipaddress
import socket
from urllib.parse import urlparse


class UnsafeAddress(ValueError):
    """The address points somewhere Thread won't connect to."""


def public_address(address: str) -> bool:
    """Globally routable addresses only (`is_global` also excludes CGNAT and fdaa::/16)."""
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_public_url(url: str) -> str:
    """Raise UnsafeAddress unless `url` is https and every address its host resolves to is public."""
    parts = urlparse(url)
    if parts.scheme != "https" or not parts.hostname:
        raise UnsafeAddress("Only https addresses are allowed.")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 443)
    except socket.gaierror:
        raise UnsafeAddress(f"Couldn't find {parts.hostname}. Check the address.") from None
    if not infos or not all(public_address(info[4][0]) for info in infos):
        raise UnsafeAddress("That address points somewhere Thread can't reach.")
    return url


def connected_address_is_public(response) -> bool:
    """True if the address an httpx streaming response is actually connected to is public. Checking the
    name before connecting isn't enough: DNS can answer differently the second time (DNS rebinding)."""
    stream = response.extensions.get("network_stream")
    peer = stream.get_extra_info("server_addr") if stream else None
    return bool(peer) and public_address(str(peer[0]))

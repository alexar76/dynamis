"""Whose X-Forwarded-For counts: the proxy in front of us, named by address.

Until 2027-01-01 the default was loopback and Docker's whole 172.16.0.0/12 pool. Every container in that range could
then write its own client address, and that address decides the probation limit per source and the admin networks.
"""
from __future__ import annotations

import ipaddress
import os
import sys


def default_gateway(route_table: str = "/proc/net/route") -> ipaddress.IPv4Address:
    """The IPv4 default gateway of this network namespace: in a container on a Docker bridge, the address a host
    nginx has when it comes in through a published port. Raises ValueError when there is none."""
    try:
        with open(route_table, encoding="ascii") as table:
            rows = [line.split() for line in table][1:]
    except OSError as exc:
        raise ValueError(f"trusted proxy 'gateway': cannot read {route_table}") from exc
    for row in rows:
        if len(row) > 7 and row[1] == "00000000" and row[7] == "00000000" and int(row[3], 16) & 2:  # RTF_GATEWAY
            raw = bytes.fromhex(row[2])
            return ipaddress.IPv4Address(raw[::-1] if sys.byteorder == "little" else raw)
    raise ValueError("trusted proxy 'gateway': this network has no default gateway")


def parse_trusted_proxies(raw: str) -> tuple:
    """Comma-separated addresses or networks, or the word ``gateway`` for the container's own default gateway (one
    address). Nonsense raises, so a wrong setting stops the start instead of trusting the wrong peers in silence."""
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    return tuple(ipaddress.ip_network(default_gateway() if part == "gateway" else part, strict=False) for part in parts)


TRUSTED_PROXIES = parse_trusted_proxies(os.environ.get("DYNAMIS_TRUSTED_PROXIES") or "127.0.0.0/8,::1/128")


def trusted_proxy(peer: str) -> bool:
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(ip in net for net in TRUSTED_PROXIES)

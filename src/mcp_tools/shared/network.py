"""Network interface enumeration and outbound route probing."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any

import psutil


def _is_usable_ipv4(ip_str: str) -> bool:
    """Return True for active non-loopback, non-link-local IPv4 addresses."""
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return False
    return not (addr.is_loopback or addr.is_link_local or addr.is_unspecified)


def list_active_ipv4_interfaces() -> list[dict[str, str]]:
    """Return active UP IPv4 interfaces on this host (no loopback/APIPA)."""
    addrs = psutil.net_if_addrs()
    try:
        stats = psutil.net_if_stats()
    except OSError:
        stats = {}

    interfaces: list[dict[str, str]] = []
    for name, entries in addrs.items():
        if name in stats and not stats[name].isup:
            continue
        for entry in entries:
            if entry.family == socket.AF_INET and _is_usable_ipv4(entry.address):
                interfaces.append({"name": name, "ip": entry.address})
    return interfaces


def probe_preferred_ip(target_host: str, port: int = 69) -> tuple[str | None, str]:
    """Determine the outbound local IPv4 address used to reach *target_host*.

    Uses a UDP socket ``connect()`` which performs a kernel routing lookup
    without transmitting any packets.
    """
    host = target_host.strip()
    if not host:
        return None, ""

    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
        if not infos:
            return None, f"no IPv4 address resolved for {host}"
        dest_addr = infos[0][4]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(dest_addr)
            local_ip = sock.getsockname()[0]
    except OSError as exc:
        return None, str(exc)

    if not _is_usable_ipv4(local_ip) and not local_ip:
        return None, "unable to determine outbound IP"
    if local_ip == "0.0.0.0":
        return None, "no route determined"
    return local_ip, ""


def get_network_info(target_host: str = "") -> dict[str, Any]:
    """Collect active IPv4 interfaces and optional outbound route toward *target_host*."""
    interfaces = list_active_ipv4_interfaces()
    preferred_ip, probe_error = probe_preferred_ip(target_host)
    info: dict[str, Any] = {
        "interfaces": interfaces,
        "preferred_ip": preferred_ip,
    }
    if probe_error:
        info["probe_error"] = probe_error
    return info

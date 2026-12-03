"""ProtocolConnection ABC and shared types for remote board access."""

from __future__ import annotations

import asyncio
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal


def expand_escapes(s: str) -> str:
    """Decode ``\\xNN`` escape sequences into control characters."""
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)


def normalize_newlines(text: str) -> str:
    """Collapse ``\\r\\n`` and lone ``\\r`` into ``\\n``."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


# ---------- shared data types ----------

@dataclass
class ConnectionConfig:
    protocol: Literal["ssh", "serial"]
    host: str = ""
    port: int = 22
    username: str = ""
    password: str = ""
    private_key: str = ""  # SSH private-key path
    baudrate: int = 115200
    timeout: float = 30.0
    prompt_pattern: str = r".*[#$>]\s*$"
    capture_file: str = ""  # serial only: append raw RX to this file
    # serial only: terminator appended to commands by ``execute()``.
    # ``"\n"`` (LF) is the default; CR-only consoles (U-Boot) need ``"\r"``.
    line_ending: str = "\n"
    extra: dict = field(default_factory=dict)


@dataclass
class ExecuteResult:
    output: str
    exit_code: int | None = None
    duration_ms: float = 0.0
    timed_out: bool = False


@dataclass
class TransferResult:
    bytes_transferred: int
    duration_ms: float


@dataclass
class SendExpectResult:
    data: str | None
    matched: bool
    timed_out: bool
    match_position: int = 0
    match_start: int = 0


# ---------- abstract connection ----------

class ProtocolConnection(ABC):
    """Unified interface for SSH / Serial / Telnet connections."""

    @abstractmethod
    async def connect(self, config: ConnectionConfig) -> None:
        ...

    @abstractmethod
    async def execute(self, command: str, timeout: float) -> ExecuteResult:
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        ...

    @abstractmethod
    async def upload(self, local: str, remote: str) -> TransferResult:
        ...

    @abstractmethod
    async def download(self, remote: str, local: str) -> TransferResult:
        ...


# ---------- connection registry ----------

_connections: dict[str, ProtocolConnection] = {}


def save_connection(cid: str, conn: ProtocolConnection) -> None:
    old = _connections.get(cid)
    if old is not None and old is not conn:
        try:
            asyncio.ensure_future(old.disconnect())
        except (RuntimeError, Exception):
            pass  # no running event loop or disconnect failed
    _connections[cid] = conn


class ConnectionNotFound(LookupError):
    """A connection reference could not be resolved to exactly one session."""

    def __init__(self, message: str, candidates: list[str]) -> None:
        super().__init__(message)
        self.candidates = candidates


def _cid_host(cid: str) -> tuple[str, str]:
    """Split a connection id into ``(scheme, host part)``.

    ``serial://COM20:115200`` → ``("serial", "COM20")``;
    ``COM20`` → ``("", "COM20")``.
    """
    scheme, sep, rest = cid.partition("://")
    if not sep:
        return "", cid.split(":")[0]
    return scheme, rest.split(":")[0]


def find_connection(
    ref: str = "", protocol: str | None = None
) -> tuple[str, ProtocolConnection]:
    """Resolve *ref* to one registered connection.

    Accepts a full connection id (``serial://COM20:115200``), just the port
    or host (``COM20``), or an empty string when exactly one connection for
    *protocol* is open.  Entries whose connection dropped are cleaned up on
    the way.  Raises :class:`ConnectionNotFound` with the candidate ids.
    """
    for cid, conn in list(_connections.items()):
        if getattr(conn, "connection_lost", False):
            remove_connection(cid)

    candidates = [
        (cid, conn)
        for cid, conn in _connections.items()
        if protocol is None or _cid_host(cid)[0] == protocol
    ]
    if not candidates:
        what = f"{protocol} connection" if protocol else "connection"
        raise ConnectionNotFound(f"No active {what}", [])

    ref = ref.strip()
    if not ref:
        if len(candidates) == 1:
            return candidates[0]
        raise ConnectionNotFound(
            "connection_id is required: more than one connection is open",
            [cid for cid, _ in candidates],
        )

    for cid, conn in candidates:
        if cid == ref:
            return cid, conn

    ref_scheme, ref_host = _cid_host(ref)
    hits = [
        (cid, conn)
        for cid, conn in candidates
        if os.path.normcase(_cid_host(cid)[1]) == os.path.normcase(ref_host)
        and (not ref_scheme or ref_scheme == _cid_host(cid)[0])
    ]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ConnectionNotFound(
            f"No active connection: {ref}", [cid for cid, _ in candidates]
        )
    raise ConnectionNotFound(
        f"connection_id {ref!r} is ambiguous", [cid for cid, _ in hits]
    )


def list_connections(protocol: str | None = None) -> list[str]:
    """Return active non-lost connection IDs, optionally filtered by *protocol*."""
    for cid, conn in list(_connections.items()):
        if getattr(conn, "connection_lost", False):
            remove_connection(cid)
    return [
        cid
        for cid in _connections
        if protocol is None or _cid_host(cid)[0] == protocol
    ]


def get_connection(cid: str) -> ProtocolConnection | None:
    return _connections.get(cid)


def remove_connection(cid: str) -> None:
    """Drop *cid* from the registry after a successful disconnect."""
    _connections.pop(cid, None)


async def disconnect_all_connections() -> None:
    for cid, conn in list(_connections.items()):
        try:
            await conn.disconnect()
        except Exception:
            pass
    _connections.clear()

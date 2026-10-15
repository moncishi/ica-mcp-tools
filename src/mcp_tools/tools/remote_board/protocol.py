"""ProtocolConnection ABC and shared types for remote board access."""

from __future__ import annotations

import asyncio

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal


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

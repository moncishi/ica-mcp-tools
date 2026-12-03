"""Lifecycle wrapper for the builtin pure-Python asyncio TFTP server."""

from __future__ import annotations

import asyncio
from pathlib import Path

from .py3tftp.protocols import TFTPServerProtocol


class BuiltinTFTPServer:
    """Manage an in-process ``TFTPServerProtocol`` UDP endpoint."""

    def __init__(self) -> None:
        self._transport: asyncio.DatagramTransport | None = None
        self._protocol: TFTPServerProtocol | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.tftp_dir: str = ""
        self.port: int = 0

    def is_running(self) -> bool:
        return self._transport is not None and not self._transport.is_closing()

    async def start(
        self,
        directory: str | Path,
        host: str = "0.0.0.0",
        port: int = 69,
    ) -> int:
        """Start serving *directory* over UDP *port*; returns bound port."""
        if self.is_running():
            await self.stop()

        root = Path(directory).resolve()
        root.mkdir(parents=True, exist_ok=True)
        loop = asyncio.get_running_loop()

        transport, protocol = await loop.create_datagram_endpoint(
            lambda: TFTPServerProtocol(host, loop, extra_opts={}, root_dir=root),
            local_addr=(host, port),
        )
        sockname = transport.get_extra_info("sockname")
        bound_port = sockname[1] if sockname else port

        self._transport = transport
        self._protocol = protocol
        self._loop = loop
        self.tftp_dir = str(root)
        self.port = bound_port
        return bound_port

    def _close_now(self) -> None:
        if self._protocol is not None:
            self._protocol.close_active_transfers()
        if self._transport is not None:
            if self._loop is not None and self._loop.is_closed():
                sock = self._transport.get_extra_info("socket")
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            else:
                try:
                    self._transport.close()
                except RuntimeError:
                    sock = self._transport.get_extra_info("socket")
                    if sock is not None:
                        try:
                            sock.close()
                        except OSError:
                            pass
        self._protocol = None
        self._transport = None
        self._loop = None
        self.tftp_dir = ""
        self.port = 0

    async def stop(self) -> None:
        """Stop the UDP server and close all active transfers."""
        self._close_now()

    def stop_sync(self) -> None:
        """Best-effort synchronous shutdown (safe from plugin ``shutdown()``)."""
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                self._close_now()
            else:
                loop.call_soon_threadsafe(self._close_now)
            return
        self._close_now()

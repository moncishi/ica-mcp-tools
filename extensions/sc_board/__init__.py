"""sc_board extension — TFTP control, reverse tunnel and work-dir file exchange.

Tools:
  - ``tftp_control``: start / stop / status the TFTPD32 server
  - ``tunnel_control``: start / stop / status the SSH reverse tunnel
  - ``file_pull``:    scp a build artifact from the build server into work_dir
  - ``file_get``:     read a work_dir file (serial logs, results) as base64

All three resolve their path arguments against ``config.work_dir`` and reject
anything that escapes it (``..`` traversal, absolute foreign paths).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import shutil
import tempfile

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.config import get_config

from .tftp_wrapper import TFTPD32Wrapper
from .tunnel import ReverseTunnel

logger = logging.getLogger(__name__)

DEFAULT_PULL_TIMEOUT = 600.0

_tunnel: ReverseTunnel | None = None  # module-level singleton


def register(mcp: FastMCP) -> None:
    """Register the sc_board tools on the FastMCP instance."""

    @mcp.tool(name="tftp_control")
    async def tftp_control(action: str, directory: str = "") -> dict:
        """Start, stop or inspect the TFTPD32 TFTP server.

        Args:
            action: ``start``, ``stop`` or ``status``.
            directory: TFTP root directory (``start`` only).  Must stay inside
                the server work dir; empty means the work dir itself.

        Returns:
            ``{"running": bool, "tftp_dir": str}``.
        """
        cfg = get_config()
        try:
            wrapper = TFTPD32Wrapper(cfg.tftpd32_dir)
        except FileNotFoundError as exc:
            raise ToolError(str(exc)) from exc

        if action == "start":
            try:
                target = (
                    str(cfg.resolve_in_work_dir(directory))
                    if directory
                    else cfg.work_dir
                )
            except ValueError as exc:
                raise ToolError(str(exc)) from exc

            started = await asyncio.to_thread(wrapper.start, target)
            if not started:
                raise ToolError(f"TFTPD32 failed to start (dir={target})")
            logger.info("TFTP started on %s", target)
            return {"running": True, "tftp_dir": target}

        if action == "stop":
            await asyncio.to_thread(wrapper.stop)
            logger.info("TFTP stopped")
            return {"running": await asyncio.to_thread(wrapper.is_running),
                    "tftp_dir": cfg.work_dir}

        if action == "status":
            running = await asyncio.to_thread(wrapper.is_running)
            return {"running": running, "tftp_dir": cfg.work_dir}

        raise ToolError(f"Unknown action: {action!r} (use start|stop|status)")

    @mcp.tool(name="tunnel_control")
    async def tunnel_control(action: str, password: str = "") -> dict:
        """Start, stop or inspect the SSH reverse tunnel to the build server.

        ``start`` opens an SSH session to ``server_host`` as ``server_user``
        and requests a remote forward for every ``tunnel_forwards`` entry, so
        each DUT port is reachable on the server as ``127.0.0.1:<local_port>``.
        A watchdog reconnects automatically every ``reconnect_interval_s``
        seconds after a drop.  The password stays in memory only; restart the
        tunnel (with the password) after an MCP server restart.

        Args:
            action: ``start``, ``stop`` or ``status``.
            password: SSH password for ``server_user`` (``start`` only).

        Returns:
            ``{"transport_active": bool, "forwards": [int], "reconnect_count": int}``.
        """
        global _tunnel
        cfg = get_config()

        if action == "start":
            if _tunnel and _tunnel.status()["transport_active"]:
                return {"status": "already_running", **_tunnel.status()}
            if not password:
                raise ToolError("start requires password")
            if not cfg.tunnel_forwards:
                raise ToolError("tunnel_forwards is empty in config")
            # A dropped-but-not-yet-reconnected instance still owns a live
            # watchdog thread that keeps grabbing the forward ports.  Stop it
            # before replacing the singleton, otherwise the old watchdog races
            # the new one for the same ports.
            if _tunnel is not None:
                await asyncio.to_thread(_tunnel.stop)
            _tunnel = ReverseTunnel(cfg)
            try:
                await asyncio.to_thread(_tunnel.start, password)
            except Exception as exc:
                _tunnel = None
                raise ToolError(f"Tunnel start failed: {exc}") from exc
            logger.info("Tunnel started: %s", _tunnel.status())
            return _tunnel.status()

        if action == "stop":
            if _tunnel:
                await asyncio.to_thread(_tunnel.stop)
                logger.info("Tunnel stopped")
                return _tunnel.status()
            return {"transport_active": False, "forwards": [],
                    "reconnect_count": 0}

        if action == "status":
            if _tunnel:
                return _tunnel.status()
            return {"transport_active": False, "forwards": [],
                    "reconnect_count": 0}

        raise ToolError(f"Unknown action: {action!r} (use start|stop|status)")

    @mcp.tool(name="file_pull")
    async def file_pull(
        source_path: str,
        password: str,
        local_name: str = "",
    ) -> dict:
        """Pull a build artifact from the build server into the work dir.

        The destination is the work dir, which is also the TFTP root, so a
        successful pull makes the file reachable for the DUT's U-Boot
        ``tftp`` download.

        Args:
            source_path: Absolute file path on the build server.
            password: Build-server password — used for this call only and
                never stored anywhere.
            local_name: File name inside the work dir; defaults to the
                basename of ``source_path``.

        Returns:
            ``{"size": int, "md5": str, "sha256": str, "local_path": str}``.
        """
        cfg = get_config()
        if not cfg.server_host:
            raise ToolError("server_host is not configured")

        name = local_name or os.path.basename(source_path.replace("\\", "/"))
        if not name:
            raise ToolError(f"Cannot derive a file name from {source_path!r}")
        try:
            target = cfg.resolve_in_work_dir(name)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        from mcp_tools.tools.remote_board.relay import pull_from_source

        # Download into a temp dir first, then move into work_dir.  work_dir
        # is the TFTP root: a half-written artifact left there on a failed
        # transfer would be served to the DUT as a corrupt firmware.
        try:
            with tempfile.TemporaryDirectory(prefix="ica-mcp-pull-") as staging_dir:
                staging = os.path.join(staging_dir, name)
                size, md5, sha256 = await asyncio.to_thread(
                    pull_from_source,
                    host=cfg.server_host,
                    port=22,
                    username=cfg.server_user,
                    password=password,
                    source_path=source_path,
                    local_path=staging,
                    timeout=DEFAULT_PULL_TIMEOUT,
                )
                await asyncio.to_thread(shutil.move, staging, str(target))
        except Exception as exc:
            raise ToolError(f"file_pull failed: {exc}") from exc

        logger.info("Pulled %s -> %s (%d bytes)", source_path, target, size)
        return {"size": size, "md5": md5, "sha256": sha256, "local_path": str(target)}

    @mcp.tool(name="file_get")
    async def file_get(filename: str, max_bytes: int = 64 * 1024 * 1024) -> dict:
        """Read a file from the work dir and return it as base64.

        Used to ship serial logs / verification results back to the caller.

        Args:
            filename: Path inside the work dir (relative names are resolved
                against it), e.g. ``logs/flash_20261010.log``.
            max_bytes: Size guard; larger files are rejected.

        Returns:
            ``{"content_b64": str, "size": int}``.
        """
        cfg = get_config()
        try:
            target = cfg.resolve_in_work_dir(filename)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        if not target.is_file():
            raise ToolError(f"File not found in work_dir: {filename}")
        if target.stat().st_size > max_bytes:
            raise ToolError(
                f"File too large: {target.stat().st_size} > {max_bytes} bytes"
            )

        def _read() -> bytes:
            with open(target, "rb") as handle:
                return handle.read()

        content = await asyncio.to_thread(_read)
        return {
            "content_b64": base64.b64encode(content).decode("ascii"),
            "size": len(content),
        }

"""sc_board extension — TFTP control, reverse tunnel and work-dir file exchange.

Tools:
  - ``tftp_control``: start / stop / status the TFTPD32 server
  - ``tunnel_control``: start / stop / status the SSH reverse tunnel
  - ``file_pull``:    scp a build artifact from the build server into staging_dir
  - ``file_get``:     read a staging_dir file (serial logs, results) as base64

All three resolve their path arguments against ``config.staging_dir`` and reject
anything that escapes it (``..`` traversal, absolute foreign paths).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
from pathlib import Path
from uuid import uuid4

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
import psutil

from mcp_tools.config import get_config
from mcp_tools.shared.network import list_active_ipv4_interfaces

from .builtin_tftp import BuiltinTFTPServer
from .poe_switch import run_switch_action, validate_poe_ports
from .tftp_wrapper import TFTPD32Wrapper
from .tunnel import ReverseTunnel

logger = logging.getLogger(__name__)

DEFAULT_PULL_TIMEOUT = 600.0

_tunnel: ReverseTunnel | None = None  # module-level singleton
_tftp_wrapper: TFTPD32Wrapper | None = None
_builtin_tftp: BuiltinTFTPServer | None = None
_tftp_dir: str = ""


def _probe_udp_port(wrapper: object | None = None, port: int = 69) -> dict:
    """Check whether UDP *port* is bound and whether our managed process owns it."""
    managed_pids: set[int] = set()
    if wrapper is None:
        managed_pids.add(os.getpid())
    else:
        proc = getattr(wrapper, "process", None)
        if proc is not None and getattr(proc, "pid", None) is not None:
            managed_pids.add(proc.pid)
        pids_fn = getattr(wrapper, "process_pids", None)
        if callable(pids_fn):
            try:
                managed_pids.update(pids_fn())
            except Exception:  # noqa: BLE001
                pass

    try:
        conns = psutil.net_connections(kind="udp")
    except (psutil.AccessDenied, OSError):
        return {
            "port_69_bound": None if port == 69 else False,
            "owned_by_server": False,
        }

    bound_pids: set[int] = set()
    bound = False
    for conn in conns:
        laddr = getattr(conn, "laddr", None)
        if laddr is not None and getattr(laddr, "port", None) == port:
            bound = True
            if getattr(conn, "pid", None) is not None:
                bound_pids.add(conn.pid)

    return {
        "port_69_bound": bound,
        "owned_by_server": bool(bound_pids & managed_pids) if bound_pids else False,
    }


def _resolve_tftpd32_dir(cfg) -> str:
    """Resolve tftpd32 directory: explicit config value or bundled installer/repo path."""
    explicit = str(getattr(cfg, "tftpd32_dir", "") or "").strip()
    if explicit:
        return explicit
    root = Path(__file__).resolve().parents[2]
    for candidate in (root / "tftpd32", root / "thirdparty" / "tftpd32"):
        if (candidate / "tftpd32.exe").exists():
            return str(candidate)
    return str(root / "tftpd32")


def _active_tftp_wrapper(cfg) -> TFTPD32Wrapper | None:
    """Return cached wrapper only if it still targets resolved *tftpd32_dir*."""
    if _tftp_wrapper is None:
        return None
    if os.path.normcase(str(getattr(_tftp_wrapper, "exe_path", ""))) != os.path.normcase(
        _resolve_tftpd32_dir(cfg)
    ):
        return None
    return _tftp_wrapper


def shutdown() -> None:
    """Stop managed TFTP server and reverse tunnel on MCP server exit."""
    global _tunnel, _tftp_wrapper, _builtin_tftp, _tftp_dir
    if _tunnel is not None:
        try:
            _tunnel.stop()
        except Exception:
            logger.warning("Failed to stop tunnel on shutdown", exc_info=True)
        _tunnel = None
    if _builtin_tftp is not None:
        try:
            _builtin_tftp.stop_sync()
        except Exception:
            logger.warning("Failed to stop builtin TFTP server on shutdown", exc_info=True)
        _builtin_tftp = None
    if _tftp_wrapper is not None:
        try:
            _tftp_wrapper.stop()
        except Exception:
            logger.warning("Failed to stop TFTP server on shutdown", exc_info=True)
        _tftp_wrapper = None
    _tftp_dir = ""


def _parse_ports_arg(ports: list[int] | str | int | None) -> list[int]:
    if ports is None or ports == "":
        return []
    if isinstance(ports, int) and not isinstance(ports, bool):
        return [ports]
    if isinstance(ports, str):
        parts = [p.strip() for p in ports.split(",") if p.strip()]
        try:
            return [int(p) for p in parts]
        except ValueError as exc:
            raise ToolError(f"Invalid ports list: {ports!r}") from exc
    if isinstance(ports, list):
        out: list[int] = []
        for item in ports:
            if isinstance(item, bool):
                raise ToolError(f"Invalid port value: {item!r}")
            try:
                out.append(int(item))
            except (TypeError, ValueError) as exc:
                raise ToolError(f"Invalid port value: {item!r}") from exc
        return out
    raise ToolError(f"Unsupported ports argument type: {type(ports).__name__}")


def _resolve_poe_targets(
    cfg,
    ports: list[int] | str | int | None,
    serial: str,
    ip: str,
) -> list[int]:
    explicit = _parse_ports_arg(ports)
    resolved: list[int] = list(explicit)

    serial_clean = (serial or "").strip()
    if serial_clean.lower().startswith("serial://"):
        serial_clean = serial_clean[len("serial://") :].split(":", 1)[0]

    ip_clean = (ip or "").strip()
    mappings = getattr(cfg, "poe_ports", []) or []

    if serial_clean:
        matches = [
            int(item["port"])
            for item in mappings
            if isinstance(item, dict)
            and os.path.normcase(str(item.get("serial", "")).strip())
            == os.path.normcase(serial_clean)
        ]
        if not matches:
            raise ToolError(
                f"No PoE port mapping found for serial={serial_clean!r} "
                f"(configured: {mappings})"
            )
        resolved.extend(matches)

    if ip_clean:
        matches = [
            int(item["port"])
            for item in mappings
            if isinstance(item, dict)
            and str(item.get("ip", "")).strip() == ip_clean
        ]
        if not matches:
            raise ToolError(
                f"No PoE port mapping found for ip={ip_clean!r} "
                f"(configured: {mappings})"
            )
        resolved.extend(matches)

    try:
        return validate_poe_ports(resolved)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def register(mcp: FastMCP) -> None:
    """Register the sc_board tools on the FastMCP instance."""

    @mcp.tool(name="tftp_control")
    async def tftp_control(action: str, directory: str = "") -> dict:
        """Start, stop or inspect the TFTP server (``builtin`` or ``tftpd32``).

        Args:
            action: ``start``, ``stop`` or ``status``.
            directory: TFTP root directory (``start`` only).  Must stay inside
                ``staging_dir``; empty means ``staging_dir`` itself.

        Returns:
            Status dict including ``running``, ``backend``, ``tftp_dir``,
            UDP port probe info, and ``local_ips`` (on ``start``).
        """
        global _tftp_wrapper, _builtin_tftp, _tftp_dir
        cfg = get_config()
        backend = getattr(cfg, "tftp_backend", "builtin")

        if backend == "builtin":
            if _tftp_wrapper is not None:
                await asyncio.to_thread(_tftp_wrapper.stop)
                _tftp_wrapper = None

            if action == "start":
                try:
                    target = (
                        str(cfg.resolve_in_staging_dir(directory))
                        if directory
                        else cfg.staging_dir
                    )
                except ValueError as exc:
                    raise ToolError(str(exc)) from exc

                if _builtin_tftp is None:
                    _builtin_tftp = BuiltinTFTPServer()

                if _builtin_tftp.is_running() and (
                    os.path.normcase(_builtin_tftp.tftp_dir) == os.path.normcase(target)
                ):
                    udp_info = await asyncio.to_thread(
                        _probe_udp_port, None, _builtin_tftp.port or 69
                    )
                    local_ips = [item["ip"] for item in list_active_ipv4_interfaces()]
                    return {
                        "running": True,
                        "already_running": True,
                        "backend": "builtin",
                        "port": _builtin_tftp.port,
                        "tftp_dir": _builtin_tftp.tftp_dir,
                        "local_ips": local_ips,
                        **udp_info,
                    }

                try:
                    bound_port = await _builtin_tftp.start(
                        target, port=getattr(cfg, "tftp_port", 69)
                    )
                except Exception as exc:
                    raise ToolError(
                        f"Builtin TFTP failed to start (dir={target}): {exc}"
                    ) from exc
                _tftp_dir = _builtin_tftp.tftp_dir
                udp_info = await asyncio.to_thread(_probe_udp_port, None, bound_port)
                local_ips = [item["ip"] for item in list_active_ipv4_interfaces()]
                logger.info("Builtin TFTP started on %s (udp/%d)", _tftp_dir, bound_port)
                return {
                    "running": True,
                    "backend": "builtin",
                    "port": bound_port,
                    "tftp_dir": _tftp_dir,
                    "local_ips": local_ips,
                    **udp_info,
                }

            if action == "stop":
                if _builtin_tftp is not None:
                    await _builtin_tftp.stop()
                _tftp_dir = ""
                udp_info = await asyncio.to_thread(
                    _probe_udp_port, None, getattr(cfg, "tftp_port", 69)
                )
                return {
                    "running": False,
                    "backend": "builtin",
                    "port": 0,
                    "tftp_dir": cfg.staging_dir,
                    **udp_info,
                }

            if action == "status":
                running = _builtin_tftp is not None and _builtin_tftp.is_running()
                actual_dir = (
                    _builtin_tftp.tftp_dir
                    if (running and _builtin_tftp is not None)
                    else cfg.staging_dir
                )
                port = (
                    _builtin_tftp.port
                    if (running and _builtin_tftp is not None)
                    else getattr(cfg, "tftp_port", 69)
                )
                udp_info = await asyncio.to_thread(_probe_udp_port, None, port)
                return {
                    "running": running,
                    "backend": "builtin",
                    "port": port if running else 0,
                    "tftp_dir": actual_dir,
                    **udp_info,
                }

            raise ToolError(f"Unknown action: {action!r} (use start|stop|status)")

        # ---- Legacy tftpd32.exe backend ----
        if _builtin_tftp is not None and _builtin_tftp.is_running():
            await _builtin_tftp.stop()

        try:
            wrapper = TFTPD32Wrapper(_resolve_tftpd32_dir(cfg))
        except FileNotFoundError as exc:
            raise ToolError(str(exc)) from exc

        active = _active_tftp_wrapper(cfg)

        if action == "start":
            try:
                target = (
                    str(cfg.resolve_in_staging_dir(directory))
                    if directory
                    else cfg.staging_dir
                )
            except ValueError as exc:
                raise ToolError(str(exc)) from exc

            current = active or wrapper
            if await asyncio.to_thread(current.is_running):
                if _tftp_dir and os.path.normcase(_tftp_dir) == os.path.normcase(target):
                    udp_info = await asyncio.to_thread(_probe_udp_port, current, 69)
                    local_ips = [item["ip"] for item in list_active_ipv4_interfaces()]
                    return {
                        "running": True,
                        "already_running": True,
                        "backend": "tftpd32",
                        "tftp_dir": _tftp_dir,
                        "local_ips": local_ips,
                        **udp_info,
                    }
                await asyncio.to_thread(current.stop)

            started = await asyncio.to_thread(wrapper.start, target)
            if not started:
                raise ToolError(f"TFTPD32 failed to start (dir={target})")
            _tftp_wrapper = wrapper
            _tftp_dir = target
            udp_info = await asyncio.to_thread(_probe_udp_port, wrapper, 69)
            local_ips = [item["ip"] for item in list_active_ipv4_interfaces()]
            logger.info("TFTP started on %s", target)
            return {
                "running": True,
                "backend": "tftpd32",
                "tftp_dir": target,
                "local_ips": local_ips,
                **udp_info,
            }

        if action == "stop":
            target_wrapper = active or wrapper
            await asyncio.to_thread(target_wrapper.stop)
            _tftp_wrapper = None
            _tftp_dir = ""
            udp_info = await asyncio.to_thread(_probe_udp_port, target_wrapper, 69)
            logger.info("TFTP stopped")
            return {
                "running": await asyncio.to_thread(target_wrapper.is_running),
                "backend": "tftpd32",
                "tftp_dir": cfg.staging_dir,
                **udp_info,
            }

        if action == "status":
            target_wrapper = active or wrapper
            running = await asyncio.to_thread(target_wrapper.is_running)
            actual_dir = _tftp_dir if (running and _tftp_dir) else cfg.staging_dir
            udp_info = await asyncio.to_thread(_probe_udp_port, target_wrapper, 69)
            return {
                "running": running,
                "backend": "tftpd32",
                "tftp_dir": actual_dir,
                **udp_info,
            }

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
            if not cfg.server_host:
                raise ToolError("server_host is not configured")
            if not cfg.server_user:
                raise ToolError("server_user is not configured")
            if not password and not cfg.server_key_path:
                raise ToolError("start requires password (or configured server_key_path)")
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
        password: str = "",
        local_name: str = "",
    ) -> dict:
        """Pull a build artifact from the build server into ``staging_dir``.

        The destination is ``staging_dir``, which is also the TFTP root, so a
        successful pull makes the file reachable for the DUT's U-Boot
        ``tftp`` download.

        Args:
            source_path: Absolute file path on the build server.
            password: Build-server password — optional if ``server_key_path``
                is configured; used for this call only and never stored.
            local_name: File name inside the work dir; defaults to the
                basename of ``source_path``.

        Returns:
            ``{"size": int, "md5": str, "sha256": str, "local_path": str}``.
        """
        cfg = get_config()
        if not cfg.server_host:
            raise ToolError("server_host is not configured")
        if not cfg.server_user:
            raise ToolError("server_user is not configured")
        if not password and not cfg.server_key_path:
            raise ToolError("password or server_key_path is required")

        name = local_name or os.path.basename(source_path.replace("\\", "/"))
        if not name:
            raise ToolError(f"Cannot derive a file name from {source_path!r}")
        try:
            target = cfg.resolve_in_staging_dir(name)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        from mcp_tools.tools.remote_board.relay import pull_from_source

        # Stage on the same volume as the final target, then atomically
        # replace it with os.replace.  staging_dir is the TFTP root: the final
        # name only appears once the download has fully succeeded, so a
        # half-written artifact is never served to the DUT.
        staging = target.parent / f".{target.name}.{uuid4().hex}.part"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            pull_kwargs: dict = {
                "host": cfg.server_host,
                "port": cfg.server_port,
                "username": cfg.server_user,
                "password": password,
                "source_path": source_path,
                "local_path": str(staging),
                "timeout": DEFAULT_PULL_TIMEOUT,
            }
            if cfg.server_key_path and not password:
                pull_kwargs["key_filename"] = cfg.server_key_path
            size, md5, sha256 = await asyncio.to_thread(pull_from_source, **pull_kwargs)
            os.replace(staging, target)
        except Exception as exc:
            try:
                os.unlink(staging)
            except OSError:
                pass
            raise ToolError(f"file_pull failed: {exc}") from exc

        logger.info("Pulled %s -> %s (%d bytes)", source_path, target, size)
        return {"size": size, "md5": md5, "sha256": sha256, "local_path": str(target)}

    @mcp.tool(name="file_get")
    async def file_get(
        filename: str,
        max_bytes: int = 64 * 1024 * 1024,
        offset: int = 0,
        tail_bytes: int = 0,
    ) -> dict:
        """Read a file from ``staging_dir`` and return it as base64 (for binary/firmware transfer; use ``host_read_file`` for UTF-8 text logs/code).

        Supports incremental polling via ``offset`` or reading log tails via
        ``tail_bytes``. ``offset`` and ``tail_bytes`` cannot both be > 0.

        Args:
            filename: Path inside the work dir (relative names are resolved
                against it), e.g. ``logs/flash_20261010.log``.
            max_bytes: Maximum bytes returned in a single call.
            offset: Byte offset to start reading from (>= 0). If past EOF
                (file recreated/truncated), resets to 0 and sets ``reset=True``.
            tail_bytes: Read up to this many bytes from the end of the file.

        Returns:
            ``{"content_b64", "size", "total_size", "offset", "next_offset",
            "truncated", "reset"}``.
        """
        if max_bytes <= 0:
            raise ToolError("max_bytes must be a positive integer")
        if offset < 0:
            raise ToolError("offset must be >= 0")
        if tail_bytes < 0:
            raise ToolError("tail_bytes must be >= 0")
        if offset > 0 and tail_bytes > 0:
            raise ToolError("offset and tail_bytes cannot both be > 0")

        cfg = get_config()
        try:
            target = cfg.resolve_in_staging_dir(filename)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        if not target.is_file():
            raise ToolError(f"File not found in staging_dir: {filename}")

        def _read() -> tuple[bytes, int, int, bool, bool]:
            total_size = target.stat().st_size
            reset = False
            if tail_bytes > 0:
                capped_tail = min(tail_bytes, max_bytes)
                start_offset = max(0, total_size - capped_tail)
                to_read = total_size - start_offset
                truncated = tail_bytes > max_bytes and total_size > max_bytes
            else:
                if offset > total_size:
                    reset = True
                    start_offset = 0
                else:
                    start_offset = offset
                to_read = min(total_size - start_offset, max_bytes)
                truncated = (start_offset + to_read) < total_size

            with open(target, "rb") as handle:
                if start_offset:
                    handle.seek(start_offset)
                data = handle.read(to_read)
            return data, start_offset, total_size, truncated, reset

        content, start_offset, total_size, truncated, reset = await asyncio.to_thread(
            _read
        )
        return {
            "content_b64": base64.b64encode(content).decode("ascii"),
            "size": len(content),
            "total_size": total_size,
            "offset": start_offset,
            "next_offset": start_offset + len(content),
            "truncated": truncated,
            "reset": reset,
        }

    @mcp.tool(name="poe_control")
    async def poe_control(
        action: str,
        ports: list[int] | str | int | None = None,
        serial: str = "",
        ip: str = "",
    ) -> dict:
        """Control or inspect TP-LINK TL-SG2206LP PoE ports (1-4) and uplink rates (5-6).

        Ports 1-4 support PoE power ``on``, ``off``, and ``cycle`` (power reset).
        Ports 5-6 are uplink-only (read-only link & Mbps stats in ``status`` /
        ``linkrate``).  Targets can be specified by switch port number(s) OR by
        configured board ``serial`` / ``ip`` mapping.

        Args:
            action: ``status``, ``on``, ``off``, ``cycle``, or ``linkrate``.
            ports: Switch port(s) 1-4 (int, ``"1,2"``, or ``[1, 2]``).
            serial: Board serial port mapped in config ``poe_ports`` (e.g. ``COM3``).
            ip: Board IP mapped in config ``poe_ports`` (e.g. ``192.168.1.10``).
        """
        cfg = get_config()
        if not getattr(cfg, "poe_enabled", False):
            raise ToolError("PoE control is disabled in config (poe_enabled=false)")
        if not getattr(cfg, "poe_host", ""):
            raise ToolError("poe_host is not configured")
        if not getattr(cfg, "poe_user", ""):
            raise ToolError("poe_user is not configured")
        if not getattr(cfg, "poe_password", ""):
            raise ToolError("poe_password is not configured")

        act = (action or "").strip().lower()
        if act not in ("status", "on", "off", "cycle", "linkrate"):
            raise ToolError(
                f"Unknown action: {action!r} (use status|on|off|cycle|linkrate)"
            )

        target_ports: list[int] | None = None
        if act in ("on", "off", "cycle"):
            target_ports = _resolve_poe_targets(cfg, ports, serial, ip)

        try:
            res = await asyncio.to_thread(
                run_switch_action,
                host=cfg.poe_host,
                user=cfg.poe_user,
                password=cfg.poe_password,
                action=act,
                target_ports=target_ports,
                port_mappings=cfg.poe_ports,
            )
        except Exception as exc:
            raise ToolError(f"PoE switch error: {exc}") from exc

        res["mappings"] = list(getattr(cfg, "poe_ports", []) or [])
        return res

"""Application configuration — dataclass + JSON file loading."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class AppConfig:
    port: int = 3456
    plugin_scan_path: str = "./extensions/"
    token: str = ""  # 空 = 不鉴权（仅调试用）
    work_dir: str = r"D:\ica-mcp"  # 唯一交换目录：固件 + 日志，TFTP 默认服务它
    tftpd32_dir: str = r"D:\004.software\tftpd客户服务端"  # tftpd32.exe + Tftpd32.ini
    server_host: str = "172.21.53.68"  # file_pull 默认源
    server_user: str = "gryphon"
    serial_rx_max_mb: int = 1
    serial_default_baud: int = 115200
    tunnel_forwards: list[dict] = field(default_factory=list)
    # [{"local_port": int, "target_host": str, "target_port": int}]
    reconnect_interval_s: int = 15

    def __post_init__(self) -> None:
        if self.port < 1 or self.port > 65535:
            raise ValueError(f"Invalid port: {self.port}")
        if self.serial_rx_max_mb < 1:
            raise ValueError(f"Invalid serial_rx_max_mb: {self.serial_rx_max_mb}")
        if self.reconnect_interval_s < 1:
            raise ValueError(
                f"Invalid reconnect_interval_s: {self.reconnect_interval_s}"
            )

    def resolve_in_work_dir(self, name: str) -> Path:
        """Resolve *name* against ``work_dir`` and reject path traversal.

        Relative names are joined onto ``work_dir``; absolute names are
        accepted only when they stay inside ``work_dir``.  Comparison is
        case-insensitive because Windows filesystems are.

        Raises:
            ValueError: when the path escapes ``work_dir``.
        """
        base = os.path.normcase(str(Path(self.work_dir).resolve()))
        candidate = Path(name)
        if not candidate.is_absolute():
            candidate = Path(self.work_dir) / candidate
        resolved = os.path.normcase(str(candidate.resolve()))

        try:
            common = os.path.commonpath([base, resolved])
        except ValueError:  # different drives → escapes work_dir
            raise ValueError(f"Path escapes work_dir: {name}") from None
        if common != base:
            raise ValueError(f"Path escapes work_dir: {name}")
        return Path(resolved)


# --------------------------------------------------------------------------
# Active configuration registry
# --------------------------------------------------------------------------
# Tools and plugins cannot receive AppConfig directly (the plugin protocol
# only passes the FastMCP instance), so the server publishes its config here.

_active_config: AppConfig | None = None


def set_config(config: AppConfig) -> None:
    """Publish *config* as the active one (called by ``create_app``)."""
    global _active_config
    _active_config = config


def get_config() -> AppConfig:
    """Return the active config, falling back to defaults."""
    return _active_config if _active_config is not None else AppConfig()


def load_config(path: str | None = None) -> AppConfig:
    """Load config from a JSON file, falling back to defaults."""
    if path is None:
        # Frozen (PyInstaller): the bundled config lives under ``_MEIPASS``.
        if getattr(sys, "frozen", False):
            candidates = [
                Path(getattr(sys, "_MEIPASS", ".")) / "config" / "mcp-server.config.json",
                Path("config/mcp-server.config.json"),
                Path.cwd() / "config" / "mcp-server.config.json",
            ]
        else:
            # Look for config relative to package, repo root, or cwd.
            repo_root = Path(__file__).resolve().parents[2]
            candidates = [
                repo_root / "config" / "mcp-server.config.json",
                Path("config/mcp-server.config.json"),
                Path.cwd() / "config" / "mcp-server.config.json",
            ]
    else:
        candidates = [Path(path)]

    known = {f.name for f in fields(AppConfig)}
    for candidate in candidates:
        if candidate.exists():
            # utf-8-sig tolerates the BOM Windows editors often add
            with open(candidate, encoding="utf-8-sig") as fh:
                data = json.load(fh)
            return AppConfig(**{k: v for k, v in data.items() if k in known})

    return AppConfig()

"""Application configuration — dataclass + JSON file loading."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path



def format_server_name(device_id: str) -> str:
    """Build MCP serverInfo.name shown in clients (e.g. Ica-mcp-a003721)."""
    clean = (device_id or "").strip() or "default"
    return f"Ica-mcp-{clean}"


@dataclass
class AppConfig:
    port: int = 3456
    plugin_scan_path: str = "./extensions/"
    token: str = ""  # 空 = 不鉴权（仅调试用）
    project_dir: str = ""  # 项目文件夹（可选）：宿主机只读工具默认根目录，自动加入只读白名单
    staging_dir: str = r"D:\ica-mcp"  # 唯一文件交换/暂存目录：固件 + 日志，TFTP 默认服务它
    readonly_allowed_dirs: list[str] = field(default_factory=list)  # 只读宿主机工具额外允许的根目录（默认始终含 project_dir 与 staging_dir）
    tftp_backend: str = "builtin"  # TFTP 后端: "builtin" (内置纯Python，默认) | "tftpd32"
    tftp_port: int = 69  # builtin TFTP 监听端口 (默认 UDP/69; 0=系统随机端口)
    tftpd32_dir: str = r"D:\ica-mcp\tftpd32"  # 随安装包自动指向 {app}\tftpd32（留空自动查找内置目录）
    server_host: str = ""  # file_pull / tunnel / ssh_relay_upload 默认源（部署时填）
    server_port: int = 22  # file_pull / tunnel / ssh_relay_upload 默认构建机端口
    server_user: str = ""  # 构建机用户名（部署时填）
    server_key_path: str = ""  # 构建机 SSH 私钥路径（可选；空 = 密码认证）
    serial_rx_max_mb: int = 1
    serial_default_baud: int = 115200
    tunnel_forwards: list[dict] = field(default_factory=list)
    # [{"local_port": int, "target_host": str, "target_port": int}]
    reconnect_interval_s: int = 15
    # TP-LINK PoE 交换机板卡上下电控制（1-4 口支持 PoE，5-6 口为上联 uplink）
    poe_enabled: bool = False
    poe_host: str = ""
    poe_user: str = "root"
    poe_password: str = ""  # 明文密码，由服务端 securityEncode 混淆后登录
    poe_ports: list[dict] = field(default_factory=list)
    # [{"port": 1..4, "serial": "COM3", "ip": "192.168.1.10"}]
    # 公网中转（relay client 出站连 Cloudflare Worker，见 relay_client.py）
    relay_enabled: bool = False  # server 启动时是否后台运行 relay 客户端
    relay_worker_url: str = ""  # wss://<worker>/device/connect，dc-cloudflare-server 接入点
    relay_token: str = ""  # Test PC 接入 worker 的 token
    relay_name: str = ""  # 本机身份名（唯一；空 = default）。多台 Test PC 时
    # 作为 deviceId 查询参数上报，远程通过 /d/<relay_name>/mcp 访问
    relay_local_url: str = "http://127.0.0.1:3456/mcp"  # 本地 FastMCP 服务
    relay_local_token: str = ""  # 本地服务 X-MCP-Token（空 = 不鉴权）

    @property
    def device_id(self) -> str:
        """Normalized deviceId reported to dc-cloudflare-server Worker."""
        return (self.relay_name or "").strip() or "default"

    @property
    def mcp_server_name(self) -> str:
        """Public MCP serverInfo.name derived from device_id."""
        return format_server_name(self.device_id)

    def __post_init__(self) -> None:
        if self.port < 1 or self.port > 65535:
            raise ValueError(f"Invalid port: {self.port}")
        if self.server_port < 1 or self.server_port > 65535:
            raise ValueError(f"Invalid server_port: {self.server_port}")
        if self.tftp_backend not in ("builtin", "tftpd32"):
            raise ValueError(
                f"Invalid tftp_backend: {self.tftp_backend!r} "
                "(must be 'builtin' or 'tftpd32')"
            )
        if self.tftp_port < 0 or self.tftp_port > 65535:
            raise ValueError(f"Invalid tftp_port: {self.tftp_port}")
        if self.serial_rx_max_mb < 1:
            raise ValueError(f"Invalid serial_rx_max_mb: {self.serial_rx_max_mb}")
        if self.reconnect_interval_s < 1:
            raise ValueError(
                f"Invalid reconnect_interval_s: {self.reconnect_interval_s}"
            )
        # relay_name 作为 deviceId 传给 Worker 做路由与 MCP 服务名标识，
        # 规则与 Worker 侧保持一致（1-64 位 [A-Za-z0-9_-]）。
        if self.relay_name and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.relay_name):
            raise ValueError(
                f"Invalid relay_name: {self.relay_name!r} "
                "(must be 1-64 chars of A-Za-z0-9_-)"
            )
        seen_poe_ports: set[int] = set()
        for entry in self.poe_ports:
            if not isinstance(entry, dict):
                raise ValueError(f"Invalid poe_ports entry (must be dict): {entry!r}")
            port = entry.get("port")
            if isinstance(port, bool) or not isinstance(port, int) or port not in (1, 2, 3, 4):
                raise ValueError(
                    f"Invalid poe_ports port: {port!r} (only PoE ports 1-4 are controllable)"
                )
            if port in seen_poe_ports:
                raise ValueError(f"Duplicate port in poe_ports: {port}")
            seen_poe_ports.add(port)

    def resolve_in_staging_dir(self, name: str) -> Path:
        """Resolve *name* against ``staging_dir`` and reject path traversal.

        Relative names are joined onto ``staging_dir``; absolute names are
        accepted only when they stay inside ``staging_dir``.  Comparison is
        case-insensitive because Windows filesystems are.

        Raises:
            ValueError: when the path escapes ``staging_dir``.
        """
        candidate = Path(name)
        if not candidate.is_absolute():
            candidate = Path(self.staging_dir) / candidate
        # Keep the real resolved path for the return value; ``os.path.normcase``
        # lowercases on Windows, which would silently mangle the name handed
        # back to callers (and to logs) even though it stays resolvable.
        resolved = candidate.resolve()
        # Comparison uses the normalised forms: Windows filesystems are
        # case-insensitive, so ``C:\Work`` and ``c:\work`` are the same root.
        base_cmp = os.path.normcase(str(Path(self.staging_dir).resolve()))
        resolved_cmp = os.path.normcase(str(resolved))

        try:
            common = os.path.commonpath([base_cmp, resolved_cmp])
        except ValueError:  # different drives → escapes staging_dir
            raise ValueError(f"Path escapes staging_dir: {name}") from None
        if common != base_cmp:
            raise ValueError(f"Path escapes staging_dir: {name}")
        return resolved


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
            if isinstance(data, dict):
                if not data.get("staging_dir") and data.get("work_dir"):
                    data["staging_dir"] = data["work_dir"]
                if not data.get("relay_worker_url") and data.get("worker_ws_url"):
                    data["relay_worker_url"] = data["worker_ws_url"]
                if not data.get("relay_token") and data.get("device_token"):
                    data["relay_token"] = data["device_token"]
                if not data.get("relay_name") and data.get("device_id"):
                    data["relay_name"] = data["device_id"]
            return AppConfig(**{k: v for k, v in data.items() if k in known})

    return AppConfig()

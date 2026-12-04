"""Tkinter control panel for the ica-mcp server.

Features:
  - Edit ``config/mcp-server.config.json`` (validated by ``AppConfig``).
  - Start / stop the MCP server as a child process; stream its log here.
  - Status panel: process, port listening, TFTP / tunnel (queried over the
    local MCP HTTP endpoint), and locally visible serial ports.

Run: ``python -m mcp_tools.gui`` (or the packaged ``ica-mcp-gui.exe``).
"""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from mcp_tools.config import AppConfig, format_server_name

try:
    import httpx
except ImportError:  # pragma: no cover - httpx is a hard dependency
    httpx = None

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\[[0-9;?]*[A-Za-z]")

INT_FIELDS = frozenset(
    {"port", "serial_rx_max_mb", "serial_default_baud", "reconnect_interval_s"}
)

# 开关字段：表单里用「启用/禁用」下拉框，保存为布尔
BOOL_FIELDS = frozenset({"relay_enabled", "poe_enabled"})

# 逗号/分号分隔的字符串列表字段
LIST_FIELDS = frozenset({"readonly_allowed_dirs"})

# 枚举选择字段：表单里用只读下拉框
CHOICE_FIELDS: dict[str, tuple[str, ...]] = {
    "tftp_backend": ("builtin", "tftpd32"),
}

# 单目录选择字段：输入框右侧附带原生系统「选择…」目录对话框按钮
DIR_PICKER_FIELDS = frozenset({"project_dir", "staging_dir", "tftpd32_dir"})

# 多目录追加字段：输入框右侧附带「添加…」目录对话框按钮（自动去重追加）
DIR_APPEND_FIELDS = frozenset({"readonly_allowed_dirs"})

# GUI 内部只读状态探测的身份头（避免每 2 秒轮询刷屏 stdout 与 Agent 审计）
PROBE_CLIENT_ID = "_gui_probe"

# (key, label) shown in the form, in display order.
# plugin_scan_path 不在表单：内部实现细节（相对 dependency 解析），
# build_config 保存时会保留 config 文件里的原值。
FORM_FIELDS: tuple[tuple[str, str], ...] = (
    ("port", "服务端口"),
    ("token", "本地鉴权 Token"),
    ("project_dir", "项目文件夹"),
    ("staging_dir", "文件交换目录"),
    ("readonly_allowed_dirs", "只读白名单目录"),
    ("tftp_backend", "TFTP 后端"),
    ("tftpd32_dir", "tftpd32 目录"),
    ("server_host", "构建服务器"),
    ("server_user", "服务器用户"),
    ("serial_rx_max_mb", "串口缓冲 MB"),
    ("serial_default_baud", "默认波特率"),
    ("reconnect_interval_s", "隧道重连间隔 (s)"),
    ("poe_enabled", "PoE 开关"),
    ("poe_host", "PoE 交换机地址"),
    ("poe_user", "PoE 用户名"),
    ("poe_password", "PoE 密码"),
    ("relay_enabled", "公网桥接"),
    ("relay_worker_url", "Worker 地址"),
    ("relay_token", "设备 Token"),
    ("relay_name", "设备 ID"),
)

# 输入框淡色占位提示文本（Placeholder）；仅用于展示提示，绝不写入配置文件
FIELD_PLACEHOLDERS: dict[str, str] = {
    "port": "默认 3456",
    "token": "留空则局域网直连不鉴权",
    "project_dir": "点击右侧选择按钮设定项目目录（host 只读工具默认目录）",
    "staging_dir": r"随安装包默认 D:\ica-mcp\files",
    "readonly_allowed_dirs": "逗号分隔，默认已含项目文件夹与文件交换目录",
    "tftpd32_dir": r"随安装包默认 D:\ica-mcp\tftpd32（留空自动查找内置目录）",
    "server_host": "构建机 IP 或域名",
    "server_user": "SSH 登录用户名",
    "serial_rx_max_mb": "默认 1",
    "serial_default_baud": "默认 115200",
    "reconnect_interval_s": "默认 15",
    "poe_host": "例如 192.168.1.100",
    "poe_user": "默认 root",
    "poe_password": "交换机登录密码",
    "relay_worker_url": "wss://<worker域名>/device/connect",
    "relay_token": "来自 Worker /admin 后台的设备 Token",
    "relay_name": "留空默认 default（仅字母/数字/_/-）",
}

# 悬停在左侧标签上时显示对应的 JSON 配置键与说明
FIELD_TOOLTIPS: dict[str, str] = {
    "port": "配置键: port — 本地 FastMCP HTTP 监听端口",
    "token": "配置键: token — 局域网直连 X-MCP-Token（留空=不鉴权）",
    "project_dir": "配置键: project_dir — 宿主机只读工具默认读取的项目根目录（自动加入只读白名单）",
    "staging_dir": "配置键: staging_dir — 固件/日志暂存与 TFTP 根目录（兼容旧键 work_dir）",
    "readonly_allowed_dirs": "配置键: readonly_allowed_dirs — 宿主机只读工具额外允许的根目录，逗号分隔",
    "tftp_backend": "配置键: tftp_backend — builtin（内置纯 Python）或 tftpd32",
    "tftpd32_dir": "配置键: tftpd32_dir — tftpd32.exe 所在目录（仅 tftp_backend=tftpd32 时使用）",
    "server_host": "配置键: server_host — file_pull / tunnel / ssh_relay_upload 默认构建机地址",
    "server_user": "配置键: server_user — 构建机 SSH 登录用户名",
    "serial_rx_max_mb": "配置键: serial_rx_max_mb — 单串口会话内存接收缓冲上限（MB）",
    "serial_default_baud": "配置键: serial_default_baud — 串口默认波特率",
    "reconnect_interval_s": "配置键: reconnect_interval_s — SSH 反向隧道断线重连间隔（秒）",
    "poe_enabled": "配置键: poe_enabled — 是否启用 TP-LINK PoE 交换机 1-4 口电源控制",
    "poe_host": "配置键: poe_host — PoE 交换机管理 IP 地址",
    "poe_user": "配置键: poe_user — PoE 交换机管理用户名",
    "poe_password": "配置键: poe_password — PoE 交换机管理密码",
    "relay_enabled": "配置键: relay_enabled — 启动服务时是否自动连接公网 Worker 桥接",
    "relay_worker_url": "配置键: relay_worker_url（别名 worker_ws_url）— Cloudflare Worker WebSocket 接入地址",
    "relay_token": "配置键: relay_token（别名 device_token）— 来自 Worker /admin 的设备接入凭据",
    "relay_name": "配置键: relay_name（别名 device_id）— 本机唯一标识，决定 /d/<deviceId>/mcp 与 Ica-mcp-<deviceId>",
}

# 设置分页按功能域分组展示，控制台不再堆砌表单项
SETTINGS_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "基础服务与 TFTP",
        ("port", "token", "project_dir", "staging_dir", "readonly_allowed_dirs", "tftp_backend", "tftpd32_dir"),
    ),
    (
        "串口与构建服务器",
        (
            "serial_default_baud",
            "serial_rx_max_mb",
            "server_host",
            "server_user",
        ),
    ),
    (
        "PoE 交换机电源控制",
        ("poe_enabled", "poe_host", "poe_user", "poe_password"),
    ),
    (
        "公网桥接 (dc-cloudflare-server) 与反向隧道",
        (
            "relay_enabled",
            "relay_worker_url",
            "relay_token",
            "relay_name",
            "reconnect_interval_s",
        ),
    ),
)

_FIELD_CAPTION: dict[str, str] = dict(FORM_FIELDS)


def append_dir_to_list_text(existing: str, new_dir: str) -> str:
    """Append *new_dir* to a comma-separated directory string without duplicates."""
    cleaned_new = os.path.normpath(new_dir.strip()) if new_dir and new_dir.strip() else ""
    items = [p.strip() for p in re.split(r"[,;\n]+", existing or "") if p.strip()]
    if not cleaned_new:
        return ", ".join(items)
    norm_existing = {os.path.normcase(os.path.normpath(p)) for p in items}
    if os.path.normcase(cleaned_new) not in norm_existing:
        items.append(cleaned_new)
    return ", ".join(items)


def status_foreground(key: str, value: str) -> str:
    """Return a muted semantic hex color for a status badge value."""
    text = (value or "").strip()
    if not text or text in ("—", "检测中…", "已停止", "未运行", "未连接", "无", "未启用"):
        return "#64748b"
    if "端口被占用" in text or text == "取不到":
        return "#b91c1c"
    if "未监听" in text:
        return "#64748b"
    if text in ("运行中", "运行", "已连接") or "监听中" in text or text.startswith("已启用"):
        return "#15803d"
    if key == "serial":
        return "#0f766e"
    return "#334155"


# ---------------------------------------------------------------------- #
#  Pure helpers (unit-testable without a Tk window)
# ---------------------------------------------------------------------- #

def base_dir() -> Path:
    """Directory that holds ``config/`` and ``extensions/``.

    Frozen (PyInstaller onedir): ``sys._MEIPASS`` (the ``_internal`` dir,
    where datas are unpacked).  Dev: the repository root.
    """
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[2]


def config_file() -> Path:
    return base_dir() / "config" / "mcp-server.config.json"


def server_command() -> list[str]:
    """How the GUI spawns the MCP server (same binary when frozen)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--serve"]
    return [sys.executable, "-m", "mcp_tools.server"]


def load_config_data(path: Path) -> dict[str, Any]:
    """Raw config dict from *path* ({} when missing/unreadable)."""
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return {}
    if not data.get("staging_dir") and data.get("work_dir"):
        data["staging_dir"] = data["work_dir"]
    if not data.get("relay_worker_url") and data.get("worker_ws_url"):
        data["relay_worker_url"] = data["worker_ws_url"]
    if not data.get("relay_token") and data.get("device_token"):
        data["relay_token"] = data["device_token"]
    if not data.get("relay_name") and data.get("device_id"):
        data["relay_name"] = data["device_id"]
    return data


def build_poe_ports(rows: dict[int, tuple[str, str]]) -> list[dict[str, Any]]:
    """Convert GUI per-port (serial, ip) rows into ``AppConfig.poe_ports`` entries."""
    result: list[dict[str, Any]] = []
    for port_no in (1, 2, 3, 4):
        raw_serial, raw_ip = rows.get(port_no, ("", ""))
        serial = str(raw_serial or "").strip()
        ip = str(raw_ip or "").strip()
        if serial or ip:
            result.append({"port": port_no, "serial": serial, "ip": ip})
    return result


def discover_serial_port_names() -> list[str]:
    """List local serial device names without opening any port."""
    try:
        import serial.tools.list_ports

        return [
            getattr(item, "device", str(item))
            for item in serial.tools.list_ports.comports()
        ]
    except Exception:  # noqa: BLE001
        return []


def build_config(
    simple: dict[str, str],
    tunnel_forwards_text: str,
    base: dict[str, Any] | None = None,
    poe_ports_rows: dict[int, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Merge form values into a full config dict, sync relay_local_*, validate.

    Raises ``ValueError`` on bad integers, bad tunnel JSON or invalid
    ``AppConfig`` values.  Unknown keys from *base* are preserved.
    """
    data: dict[str, Any] = dict(base or {})
    if "staging_dir" in simple:
        data.pop("work_dir", None)
    for key, raw in simple.items():
        raw = raw.strip() if isinstance(raw, str) else raw
        if key in INT_FIELDS:
            try:
                data[key] = int(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} 必须是整数: {raw!r}") from exc
        elif key in BOOL_FIELDS:
            data[key] = raw in ("启用", "true", "1", "yes", "on")
        elif key in LIST_FIELDS:
            if isinstance(raw, list):
                data[key] = [str(x).strip() for x in raw if str(x).strip()]
            else:
                data[key] = [p.strip() for p in re.split(r"[,;\n]+", str(raw)) if p.strip()]
        else:
            data[key] = raw

    try:
        forwards = json.loads(tunnel_forwards_text or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError(f"tunnel_forwards 不是合法 JSON: {exc}") from exc
    if not isinstance(forwards, list):
        raise ValueError("tunnel_forwards 必须是 JSON 数组")
    data["tunnel_forwards"] = forwards

    if poe_ports_rows is not None:
        data["poe_ports"] = build_poe_ports(poe_ports_rows)

    sync_relay_local_fields(data)

    known = {f.name for f in fields(AppConfig)}
    AppConfig(**{k: v for k, v in data.items() if k in known})
    return data


def sync_relay_local_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Keep ``relay_local_url`` port and ``relay_local_token`` synced on save.

    Only rewrites the port when ``relay_local_url`` targets loopback
    (``localhost`` or ``127.0.0.1``).
    """
    defaults = AppConfig()
    port = int(data.get("port", defaults.port) or defaults.port)
    token = str(data.get("token", ""))
    data["relay_local_token"] = token

    raw_url = str(data.get("relay_local_url") or defaults.relay_local_url)
    parsed = urlsplit(raw_url)
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "127.0.0.1"):
        scheme = parsed.scheme or "http"
        path = parsed.path or "/mcp"
        data["relay_local_url"] = urlunsplit(
            (scheme, f"{host}:{port}", path, parsed.query, "")
        )
    return data


def popen_server_kwargs() -> dict[str, Any]:
    """Return platform-specific ``Popen`` kwargs allowing graceful shutdown."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {}


def send_graceful_stop(proc: subprocess.Popen | Any) -> None:
    """Signal the child MCP server to run its FastMCP lifespan shutdown."""
    if sys.platform == "win32":
        ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", None)
        if ctrl_break is not None:
            try:
                proc.send_signal(ctrl_break)
                return
            except (OSError, ValueError, AttributeError):
                pass
    proc.terminate()


def discover_interaction_streams(staging_dir: str | Path) -> list[tuple[str, Path]]:
    """Discover active instance log files under ``<staging_dir>/logs``.

    Returns ``[(display_label, path), ...]`` with ``Agent 审计`` first when
    present, followed by per-connection interaction logs from the newest
    server instance.
    """
    logs_dir = Path(staging_dir) / "logs"
    if not logs_dir.is_dir():
        return []

    candidates = [
        p
        for p in logs_dir.glob("*.log")
        if p.is_file() and "_" in p.stem
    ]
    if not candidates:
        return []

    # Sort newest first; identify current instance prefix by its 2-part stem
    # prefix ``YYYYMMDD_HHMMSS_<pid>_...`` -> 3 underscore tokens.
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    newest_parts = candidates[0].stem.split("_", 3)
    prefix = (
        "_".join(newest_parts[:3]) + "_"
        if len(newest_parts) >= 4
        else ""
    )

    streams: list[tuple[str, Path]] = []
    audit_entry: tuple[str, Path] | None = None
    for path in candidates:
        if prefix and not path.name.startswith(prefix):
            continue
        tail = path.stem[len(prefix) :] if prefix else path.stem
        if tail == "audit":
            audit_entry = ("Agent 审计", path)
        else:
            streams.append((tail, path))

    streams.sort(key=lambda item: item[0])
    if audit_entry is not None:
        return [audit_entry, *streams]
    return streams


def read_log_incremental(
    path: Path, offset: int, max_bytes: int = 65536
) -> tuple[str, int]:
    """Read appended UTF-8 text from *path* starting at *offset*.

    If *path* was rotated/truncated (``size < offset``), resets to read the
    tail (bounded by *max_bytes*).
    """
    if not path.is_file():
        return "", 0
    try:
        size = path.stat().st_size
    except OSError:
        return "", offset

    if offset < 0 or offset > size:
        start = max(0, size - max_bytes)
    else:
        start = offset
    to_read = min(size - start, max_bytes)
    if to_read <= 0:
        return "", size

    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            chunk = fh.read(to_read)
    except OSError:
        return "", offset
    return chunk.decode("utf-8", errors="replace"), start + len(chunk)


_AUDIT_CLIENT_RE = re.compile(r"\bclient=([^\s]+)")


def read_last_client_id(staging_dir: str | Path) -> str:
    """Return the most recent ``client=<id>`` from the newest audit log."""
    for label, path in discover_interaction_streams(staging_dir):
        if label == "Agent 审计":
            text, _ = read_log_incremental(path, -1, max_bytes=8192)
            for line in reversed(text.splitlines()):
                m = _AUDIT_CLIENT_RE.search(line)
                if m:
                    return m.group(1)
    return "—"


def write_config(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def probe_port(port: int, host: str = "127.0.0.1", timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def parse_sse(text: str) -> dict[str, Any] | None:
    """Extract the first JSON object from an SSE ``data:`` stream."""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            try:
                return json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
    return None


def extract_tool_result(payload: Any) -> Any:
    """Pull the tool's structured result out of a JSON-RPC response."""
    if not isinstance(payload, dict):
        return payload
    result = payload.get("result", payload)
    if not isinstance(result, dict):
        return result
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        # FastMCP may wrap the value under "result" for object schemas.
        return structured.get("result", structured)
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            try:
                return json.loads(item["text"])
            except (json.JSONDecodeError, TypeError):
                return item["text"]
    return result


def mcp_call(port: int, token: str, tool: str, arguments: dict) -> Any:
    """Invoke a tool on the local MCP server over streamable HTTP."""
    if httpx is None:
        raise RuntimeError("httpx not available")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "X-Client-ID": PROBE_CLIENT_ID,
    }
    if token:
        headers["X-MCP-Token"] = token
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    resp = httpx.post(
        f"http://127.0.0.1:{port}/mcp",
        json=payload,
        headers=headers,
        timeout=3.0,
    )
    resp.raise_for_status()
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        parsed = parse_sse(resp.text)
        if parsed is None:
            raise RuntimeError("no JSON in SSE response")
        return extract_tool_result(parsed)
    return extract_tool_result(resp.json())


def list_serial_ports() -> list[str]:
    try:
        from serial.tools import list_ports
    except ImportError:  # pragma: no cover
        return []
    return sorted(p.device for p in list_ports.comports())


def about_info() -> list[tuple[str, str]]:
    """Facts shown on the Help tab (pure: no Tk, no I/O side effects)."""
    import platform

    from mcp_tools import __release_date__, __version__

    frozen = bool(getattr(sys, "frozen", False))
    root = base_dir()
    return [
        ("软件", "ica-mcp-server 控制台"),
        ("版本号", __version__),
        ("发布时间", __release_date__),
        ("Python", platform.python_version()),
        ("运行模式", "安装包" if frozen else "源码运行"),
        ("程序目录", str(root)),
        ("配置文件", str(root / "config" / "mcp-server.config.json")),
    ]


def derive_connection_info(cfg: dict[str, Any] | None = None) -> dict[str, str]:
    """Derive local and public OAuth MCP URLs from config (pure, no Tk)."""
    data = cfg or {}
    defaults = AppConfig()
    raw_port = data.get("port", defaults.port)
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        port = defaults.port

    local_token = str(data.get("token", "") or "").strip()
    worker_url = str(data.get("relay_worker_url", "") or "").strip()
    relay_name = str(data.get("relay_name", "") or "").strip()
    device_id = relay_name or "default"

    origin = ""
    if worker_url:
        parts = urlsplit(worker_url)
        if parts.scheme and parts.netloc:
            http_scheme = (
                "https"
                if parts.scheme in ("wss", "https")
                else "http"
                if parts.scheme in ("ws", "http")
                else parts.scheme
            )
            origin = urlunsplit((http_scheme, parts.netloc, "", "", ""))

    origin_display = origin or "https://<worker域名>"
    if device_id == "default":
        public_mcp_url = f"{origin_display}/mcp"
    else:
        public_mcp_url = f"{origin_display}/d/{device_id}/mcp"

    return {
        "origin": origin_display,
        "has_worker_url": "1" if origin else "0",
        "device_id": device_id,
        "server_name": format_server_name(device_id),
        "public_mcp_url": public_mcp_url,
        "health_url": f"{origin_display}/health?deviceId={device_id}",
        "admin_url": f"{origin_display}/admin",
        "authorize_url": f"{origin_display}/authorize",
        "token_url": f"{origin_display}/token",
        "local_mcp_url": f"http://127.0.0.1:{port}/mcp",
        "lan_mcp_url": f"http://<本机局域网IP>:{port}/mcp",
        "local_token_hint": (
            "需在请求头携带 X-MCP-Token（与「设置」中的 token 一致）"
            if local_token
            else "当前 token 为空，局域网直连无需鉴权"
        ),
    }


def build_connection_guide(cfg: dict[str, Any] | None = None) -> str:
    """Build the human-readable MCP & OAuth connection guide shown on Help tab."""
    info = derive_connection_info(cfg)
    origin = info["origin"]
    device_id = info["device_id"]
    lines = [
        "【一、按当前设置自动推导的连接地址】",
        f"  MCP 显示名称        : {info['server_name']}",
        f"  公网 MCP Server URL : {info['public_mcp_url']}",
        f"  设备在线状态检查    : {info['health_url']}  (bridgeOnline=true 即在线)",
        f"  设备与 Token 后台   : {info['admin_url']}  (管理密码 + 手机 2FA 登录)",
        f"  局域网直连 URL      : {info['lan_mcp_url']}  (本机: {info['local_mcp_url']})",
        "",
        "【二、公网链接推导规则】",
        "  1. 取「设置 → Worker 地址」(配置键 relay_worker_url，如 wss://dc.monci.top/device/connect)，",
        "     将 wss:// 换成 https:// 并去掉路径，得到根域名 <origin>。",
        "  2. 「设备 ID」(配置键 relay_name) 留空或填 default 时：",
        f"     MCP URL = {origin}/mcp",
        "  3. 「设备 ID」填写了具体设备名 (如 a003721，仅允许字母/数字/_/-) 时：",
        f"     MCP URL = {origin}/d/<设备ID>/mcp",
        "  4. 健康检查固定为：<origin>/health?deviceId=<设备ID>",
        "  5. 设备管理后台固定为：<origin>/admin（可在网页中新增/重置/删除 relay_token）",
        "",
        "【三、OAuth 2.1 客户端接入配置（Gemini / Claude / Codex / MCP Inspector）】",
        "  • Transport (传输方式) : Streamable HTTP",
        f"  • MCP Server URL       : {info['public_mcp_url']}",
        "  • 方式 A（支持自动发现的客户端：Gemini Spark / Claude / MCP Inspector / Gemini CLI）：",
        "      直接填上面的 MCP Server URL 即可，Worker 已支持 RFC 9728 / RFC 8414 / DCR / CIMD。",
        "      Gemini CLI (~/.gemini/settings.json) 示例：",
        f'      "{device_id}": {{ "httpUrl": "{info["public_mcp_url"]}", "oauth": {{ "enabled": true }} }}',
        "  • 方式 B（若平台要求手动填 OAuth 参数，如部分 Gemini Enterprise / Connected Apps）：",
        f"      Authorization URL : {info['authorize_url']}",
        f"      Token URL         : {info['token_url']}",
        "      Scope             : mcp:tools offline_access",
        "      Client ID / Secret: 填 Worker 的 STATIC_CLIENTS_JSON 预置凭据（默认 client_id=gemini-web）",
        "      Redirect URI      : https://vertexaisearch.cloud.google.com/oauth-redirect",
        "  • 浏览器授权步骤：连接后跳转至 /authorize，输入 Worker 管理密码（开启 TOTP 时加 6 位动态码）确认即可。",
        "",
        "【四、局域网直连配置】",
        f"  • URL  : {info['lan_mcp_url']}（本机调试用 {info['local_mcp_url']}）",
        f"  • 鉴权 : {info['local_token_hint']}",
        "  • 完整工具参数说明见项目根目录 MCP-TOOLS.md 与 usage.md。",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------- #
#  GUI widgets helpers
# ---------------------------------------------------------------------- #

class _PlaceholderField:
    """Wrap a ttk.Entry + StringVar with muted gray placeholder text.

    Exposes ``get()`` / ``set(value)`` like ``tk.StringVar`` so callers never
    accidentally read or persist the placeholder string as a real config value.
    """

    NORMAL_FG = "#0f172a"
    PLACEHOLDER_FG = "#94a3b8"

    def __init__(
        self,
        entry: Any,
        var: Any,
        placeholder: str,
    ) -> None:
        self.entry = entry
        self.var = var
        self.placeholder = placeholder
        self._showing_placeholder = False
        self._apply_placeholder()
        entry.bind("<FocusIn>", self._on_focus_in, add="+")
        entry.bind("<FocusOut>", self._on_focus_out, add="+")

    def _set_style(self, is_placeholder: bool) -> None:
        try:
            self.entry.configure(
                style="Placeholder.TEntry" if is_placeholder else "TEntry",
                foreground=self.PLACEHOLDER_FG if is_placeholder else self.NORMAL_FG,
            )
        except Exception:  # noqa: BLE001 - mock/headless widget
            pass

    def _apply_placeholder(self) -> None:
        if not self.placeholder:
            self._showing_placeholder = False
            self._set_style(False)
            return
        self._showing_placeholder = True
        self.var.set(self.placeholder)
        self._set_style(True)

    def _on_focus_in(self, _event=None) -> None:
        if self._showing_placeholder:
            self._showing_placeholder = False
            self.var.set("")
            self._set_style(False)

    def _on_focus_out(self, _event=None) -> None:
        if not self.var.get():
            self._apply_placeholder()

    def get(self) -> str:
        if self._showing_placeholder:
            return ""
        return self.var.get()

    def set(self, value: str) -> None:
        text = "" if value is None else str(value)
        if text:
            self._showing_placeholder = False
            self.var.set(text)
            self._set_style(False)
        else:
            self._apply_placeholder()


def _attach_tooltip(widget: tk.Widget, text: str) -> None:
    """Attach a lightweight hover tooltip to a Tk/ttk widget."""
    if not text:
        return
    tip_win: list[tk.Toplevel | None] = [None]

    def _show(_event=None) -> None:
        if tip_win[0] is not None:
            return
        try:
            x = widget.winfo_rootx() + 12
            y = widget.winfo_rooty() + widget.winfo_height() + 4
            win = tk.Toplevel(widget)
            win.wm_overrideredirect(True)
            win.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                win,
                text=text,
                justify="left",
                background="#f8fafc",
                foreground="#334155",
                relief="solid",
                borderwidth=1,
                padx=8,
                pady=4,
                font=("", 9),
            )
            lbl.pack()
            tip_win[0] = win
        except Exception:  # noqa: BLE001
            pass

    def _hide(_event=None) -> None:
        win = tip_win[0]
        tip_win[0] = None
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass

    widget.bind("<Enter>", _show, add="+")
    widget.bind("<Leave>", _hide, add="+")
    widget.bind("<Destroy>", _hide, add="+")


# ---------------------------------------------------------------------- #
#  GUI
# ---------------------------------------------------------------------- #

class ControlPanel:
    POLL_MS = 100      # log drain
    STATUS_MS = 2000   # status refresh

    STDOUT_STREAM = "服务日志 (stdout)"

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.proc: subprocess.Popen | None = None
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.status_queue: queue.Queue[dict] = queue.Queue()
        self.status_stop = threading.Event()
        self.entries: dict[str, tk.StringVar] = {}
        self.status_vars: dict[str, tk.StringVar] = {}
        self._status_labels: dict[str, ttk.Label] = {}
        self._runtime_lock = threading.Lock()
        self._runtime_snapshot: dict[str, Any] = {
            "port": AppConfig().port,
            "token": "",
            "staging_dir": AppConfig().staging_dir,
            "poe": "未启用",
        }
        self._stdout_history: deque[str] = deque(maxlen=2000)
        self._streams_map: dict[str, Path] = {}
        self._stream_offset = 0
        self._current_stream = self.STDOUT_STREAM

        root.title("ica-mcp-server 控制台")
        root.geometry("940x720")
        try:
            root.minsize(780, 560)
        except Exception:  # noqa: BLE001 - mock root in unit tests
            pass
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._set_icon(root)
        self._configure_style(root)

        # 控制台居左作为默认主视图；参数全部分类收进「设置」分页
        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=6, pady=6)
        self.console = ttk.Frame(self.notebook)
        self.settings_tab = ttk.Frame(self.notebook)
        self.help_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.console, text="  控制台  ")
        self.notebook.add(self.settings_tab, text="  设置  ")
        self.notebook.add(self.help_tab, text="  帮助  ")
        self.notebook.select(self.console)

        self._build_console()
        self._build_settings()
        self._build_help(self.help_tab)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        self._load_form()
        self._status_thread = threading.Thread(
            target=self._status_loop, daemon=True
        )
        self._status_thread.start()
        root.after(self.POLL_MS, self._drain_log)
        root.after(self.STATUS_MS, self._drain_status)

    # ---------------- UI construction ---------------- #

    @staticmethod
    def _configure_style(root: tk.Tk) -> None:
        try:
            style = ttk.Style(root)
            available = set(style.theme_names())
            for candidate in ("vista", "clam", "default"):
                if candidate in available:
                    style.theme_use(candidate)
                    break
            style.configure("TNotebook.Tab", padding=(16, 7), font=("", 10))
            style.configure("TLabelframe", padding=(10, 6))
            style.configure("TLabelframe.Label", font=("", 9, "bold"))
            style.configure("StatusVal.TLabel", font=("", 9, "bold"))
            style.configure("Placeholder.TEntry", foreground=_PlaceholderField.PLACEHOLDER_FG)
        except Exception:  # noqa: BLE001 - headless/mocked ttk
            pass

    def _set_icon(self, root: tk.Tk) -> None:
        """Set window/taskbar icon: bundled logo.png (frozen) or repo logo."""
        candidates = [
            base_dir() / "logo.png",  # PyInstaller --add-data thirdparty/logo/logo.png;.
            base_dir() / "thirdparty" / "logo" / "logo.png",  # dev repo root
        ]
        for path in candidates:
            if path.exists():
                try:
                    photo = tk.PhotoImage(file=str(path))
                    root.iconphoto(False, photo)
                    self._icon = photo  # keep a reference so Tk doesn't GC it
                except tk.TclError:
                    continue
                break

    def _build_help(self, parent) -> None:
        """Help tab: software info + derived MCP / OAuth connection guide."""
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True, padx=14, pady=10)

        info_box = ttk.LabelFrame(wrap, text="软件信息")
        info_box.pack(fill="x", pady=(0, 8))
        grid = ttk.Frame(info_box)
        grid.pack(fill="x")
        items = about_info()
        # 前 4 项两列排布，长路径（运行模式/程序目录/配置文件）独占整行
        compact = items[:4]
        full_row = items[4:]
        for idx, (key, value) in enumerate(compact):
            r, c = divmod(idx, 2)
            ttk.Label(grid, text=f"{key}：", foreground="#555").grid(
                row=r, column=c * 2, sticky="e", padx=(8 if c else 0, 4), pady=2
            )
            ttk.Label(grid, text=value).grid(
                row=r, column=c * 2 + 1, sticky="w", padx=(0, 12), pady=2
            )
        base_r = (len(compact) + 1) // 2
        for offset, (key, value) in enumerate(full_row):
            ttk.Label(grid, text=f"{key}：", foreground="#555").grid(
                row=base_r + offset, column=0, sticky="e", padx=(0, 4), pady=2
            )
            ttk.Label(grid, text=value).grid(
                row=base_r + offset, column=1, columnspan=3, sticky="w", pady=2
            )
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)

        guide_box = ttk.LabelFrame(wrap, text="MCP 客户端连接与 OAuth 接入指南")
        guide_box.pack(fill="both", expand=True)

        quick = ttk.Frame(guide_box)
        quick.pack(fill="x", pady=(0, 6))
        ttk.Label(quick, text="公网 MCP URL：", foreground="#475569").pack(side="left")
        self.help_public_url_var = tk.StringVar(value="")
        url_entry = ttk.Entry(
            quick, textvariable=self.help_public_url_var, state="readonly"
        )
        url_entry.pack(side="left", fill="x", expand=True, padx=(4, 6))
        ttk.Button(quick, text="复制 URL", command=self._copy_public_mcp_url).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(quick, text="刷新推导", command=self._refresh_help).pack(side="left")

        text_wrap = ttk.Frame(guide_box)
        text_wrap.pack(fill="both", expand=True)
        self.help_guide_text = tk.Text(
            text_wrap,
            wrap="word",
            font=("Consolas", 9),
            bg="#f8fafc",
            fg="#1e293b",
            relief="flat",
            padx=8,
            pady=6,
            state="disabled",
        )
        sb = ttk.Scrollbar(text_wrap, orient="vertical", command=self.help_guide_text.yview)
        self.help_guide_text.configure(yscrollcommand=sb.set)
        self.help_guide_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _current_form_cfg(self) -> dict[str, Any]:
        """Read current form values for Help tab live URL derivation."""
        if not self.entries:
            return {}
        return {
            "port": self.entries.get("port").get() if "port" in self.entries else AppConfig().port,
            "token": self.entries.get("token").get() if "token" in self.entries else "",
            "relay_worker_url": (
                self.entries.get("relay_worker_url").get()
                if "relay_worker_url" in self.entries
                else ""
            ),
            "relay_name": (
                self.entries.get("relay_name").get() if "relay_name" in self.entries else ""
            ),
        }

    def _refresh_help(self) -> None:
        """Refresh derived MCP URLs and guide text on the Help tab."""
        if not hasattr(self, "help_guide_text"):
            return
        cfg = self._current_form_cfg()
        info = derive_connection_info(cfg)
        self.help_public_url_var.set(info["public_mcp_url"])
        guide = build_connection_guide(cfg)
        self.help_guide_text.configure(state="normal")
        self.help_guide_text.delete("1.0", "end")
        self.help_guide_text.insert("1.0", guide)
        self.help_guide_text.configure(state="disabled")

    def _copy_public_mcp_url(self) -> None:
        url = self.help_public_url_var.get().strip() if hasattr(self, "help_public_url_var") else ""
        if not url:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.root.update()
        except Exception:  # noqa: BLE001
            pass

    def _on_tab_changed(self, _event=None) -> None:
        try:
            if self.notebook.select() == str(self.help_tab):
                self._refresh_help()
        except Exception:  # noqa: BLE001
            pass

    def _build_console(self) -> None:
        self._build_status()
        self._build_buttons()
        self._build_log()

    def _build_status(self) -> None:
        frame = ttk.LabelFrame(self.console, text="运行状态")
        frame.pack(fill="x", padx=8, pady=(8, 4))
        labels = (
            ("service", "服务"),
            ("port", "端口"),
            ("tftp", "TFTP"),
            ("tunnel", "隧道"),
            ("serial", "串口"),
            ("poe", "PoE 开关"),
        )
        for idx, (key, caption) in enumerate(labels):
            row = idx // 3
            col_base = (idx % 3) * 2
            ttk.Label(frame, text=f"{caption}：", foreground="#475569").grid(
                row=row, column=col_base, sticky="e", padx=(10, 2), pady=4
            )
            var = tk.StringVar(value="检测中…")
            self.status_vars[key] = var
            lbl = ttk.Label(
                frame,
                textvariable=var,
                foreground=status_foreground(key, "检测中…"),
                style="StatusVal.TLabel",
            )
            lbl.grid(row=row, column=col_base + 1, sticky="w", padx=(0, 12), pady=4)
            self._status_labels[key] = lbl
        for col in (1, 3, 5):
            frame.columnconfigure(col, weight=1)

    def _build_buttons(self) -> None:
        frame = ttk.Frame(self.console)
        frame.pack(fill="x", padx=8, pady=(2, 4))
        self.start_btn = ttk.Button(frame, text="启动服务", command=self._start)
        self.start_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = ttk.Button(
            frame, text="停止服务", command=self._stop, state="disabled"
        )
        self.stop_btn.pack(side="left", padx=(0, 8))
        ttk.Button(frame, text="清空日志", command=self._clear_log).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(
            frame,
            text="参数设置…",
            command=lambda: self.notebook.select(self.settings_tab),
        ).pack(side="right")

    def _build_log(self) -> None:
        frame = ttk.LabelFrame(self.console, text="实时日志与交互流")
        frame.pack(fill="both", expand=True, padx=8, pady=(2, 8))

        toolbar = ttk.Frame(frame)
        toolbar.pack(fill="x", padx=4, pady=(2, 6))
        ttk.Label(toolbar, text="日志视图:").pack(side="left", padx=(0, 6))
        self.stream_var = tk.StringVar(value=self.STDOUT_STREAM)
        self.stream_combo = ttk.Combobox(
            toolbar,
            textvariable=self.stream_var,
            values=(self.STDOUT_STREAM,),
            state="readonly",
            width=32,
        )
        self.stream_combo.pack(side="left", padx=(0, 16))
        self.stream_combo.bind("<<ComboboxSelected>>", self._on_stream_selected)

        ttk.Label(toolbar, text="最近操作方:", foreground="#475569").pack(side="left")
        self.client_id_var = tk.StringVar(value="—")
        ttk.Label(
            toolbar, textvariable=self.client_id_var, foreground="#0f766e",
            style="StatusVal.TLabel",
        ).pack(side="left", padx=(6, 0))

        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            body,
            height=18,
            state="disabled",
            font=("Consolas", 9),
            wrap="none",
            bg="#181c22",
            fg="#e6edf3",
            insertbackground="#e6edf3",
            selectbackground="#264f78",
            relief="flat",
            padx=8,
            pady=6,
        )
        v_scroll = ttk.Scrollbar(body, orient="vertical", command=self.log_text.yview)
        h_scroll = ttk.Scrollbar(body, orient="horizontal", command=self.log_text.xview)
        self.log_text.configure(
            yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        v_scroll.grid(row=0, column=1, sticky="ns")
        h_scroll.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

    def _build_settings(self) -> None:
        # 底部固定保存栏，避免分类表单较长时把保存按钮顶出视口
        footer = ttk.Frame(self.settings_tab)
        footer.pack(side="bottom", fill="x", padx=12, pady=(6, 10))
        ttk.Button(footer, text="保存配置", command=self._save).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(footer, text="重新加载", command=self._reload_form).pack(
            side="left", padx=(0, 12)
        )
        self.settings_status_var = tk.StringVar(
            value="config/mcp-server.config.json（保存后重启服务生效）"
        )
        ttk.Label(
            footer, textvariable=self.settings_status_var, foreground="#475569"
        ).pack(side="left")

        scroll_wrap = ttk.Frame(self.settings_tab)
        scroll_wrap.pack(side="top", fill="both", expand=True, padx=8, pady=(8, 0))
        canvas = tk.Canvas(scroll_wrap, highlightthickness=0, borderwidth=0)
        v_scroll = ttk.Scrollbar(
            scroll_wrap, orient="vertical", command=canvas.yview
        )
        inner = ttk.Frame(canvas)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=v_scroll.set)

        inner.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(win_id, width=e.width),
        )

        def _on_mousewheel(event) -> None:
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-2, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(2, "units")
            elif getattr(event, "delta", 0):
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            canvas.bind(seq, _on_mousewheel)
            inner.bind(seq, _on_mousewheel)

        canvas.pack(side="left", fill="both", expand=True)
        v_scroll.pack(side="right", fill="y")

        self.poe_port_vars: dict[int, tuple[tk.StringVar, tk.StringVar]] = {}
        self._poe_serial_combos: list[ttk.Combobox] = []
        self._build_settings_groups(inner)

    def _build_settings_groups(self, parent: ttk.Frame) -> None:
        port_choices = discover_serial_port_names()
        for group_title, keys in SETTINGS_GROUPS:
            card = ttk.LabelFrame(parent, text=group_title)
            card.pack(fill="x", padx=6, pady=(0, 10))
            for idx, key in enumerate(keys):
                caption = _FIELD_CAPTION[key]
                row = idx // 2
                col_base = (idx % 2) * 2
                lbl = ttk.Label(card, text=caption)
                lbl.grid(
                    row=row, column=col_base, sticky="e", padx=(8, 6), pady=4
                )
                _attach_tooltip(lbl, FIELD_TOOLTIPS.get(key, ""))
                var = tk.StringVar()
                if key in BOOL_FIELDS:
                    self.entries[key] = var
                    widget: tk.Widget = ttk.Combobox(
                        card,
                        textvariable=var,
                        values=("启用", "禁用"),
                        state="readonly",
                        width=32,
                    )
                elif key in CHOICE_FIELDS:
                    self.entries[key] = var
                    widget = ttk.Combobox(
                        card,
                        textvariable=var,
                        values=CHOICE_FIELDS[key],
                        state="readonly",
                        width=32,
                    )
                elif key in DIR_PICKER_FIELDS or key in DIR_APPEND_FIELDS:
                    wrap = ttk.Frame(card)
                    entry = ttk.Entry(wrap, textvariable=var, width=26)
                    entry.pack(side="left", fill="x", expand=True)
                    placeholder = FIELD_PLACEHOLDERS.get(key, "")
                    field_ref: Any = (
                        _PlaceholderField(entry, var, placeholder)
                        if placeholder
                        else var
                    )
                    self.entries[key] = field_ref
                    is_append = key in DIR_APPEND_FIELDS
                    btn_text = "添加…" if is_append else "选择…"
                    ttk.Button(
                        wrap,
                        text=btn_text,
                        width=6,
                        command=lambda k=key, cap=caption, f=field_ref, app=is_append: self._pick_directory(
                            k, cap, f, append=app
                        ),
                    ).pack(side="left", padx=(4, 0))
                    widget = wrap
                else:
                    widget = ttk.Entry(card, textvariable=var, width=34)
                    placeholder = FIELD_PLACEHOLDERS.get(key, "")
                    self.entries[key] = (
                        _PlaceholderField(widget, var, placeholder)
                        if placeholder
                        else var
                    )
                widget.grid(
                    row=row, column=col_base + 1, sticky="we", padx=(0, 12), pady=4
                )
            for col in (1, 3):
                card.columnconfigure(col, weight=1)

            extra_row = (len(keys) + 1) // 2
            if "poe_enabled" in keys:
                self._build_poe_map_grid(card, extra_row, port_choices)
            elif "relay_enabled" in keys:
                tunnel_lbl = ttk.Label(card, text="隧道转发表")
                tunnel_lbl.grid(
                    row=extra_row, column=0, sticky="ne", padx=(8, 6), pady=4
                )
                _attach_tooltip(
                    tunnel_lbl,
                    '配置键: tunnel_forwards — JSON 数组，如 [{"local_port": 10022, "target_host": "192.168.1.5", "target_port": 22}]',
                )
                self.tunnel_text = tk.Text(
                    card, height=4, width=44, font=("Consolas", 9)
                )
                self.tunnel_text.grid(
                    row=extra_row,
                    column=1,
                    columnspan=3,
                    sticky="we",
                    padx=(0, 12),
                    pady=(4, 6),
                )

    def _pick_directory(
        self, key: str, caption: str, field_ref: Any, *, append: bool = False
    ) -> None:
        """Open native OS folder picker dialog and populate *field_ref*."""
        current = field_ref.get().strip()
        initial = ""
        if current:
            first = re.split(r"[,;\n]+", current)[0].strip() if append else current
            if first and os.path.isdir(first):
                initial = first
        chosen = filedialog.askdirectory(
            parent=self.root,
            title=f"选择{caption}",
            initialdir=initial or None,
        )
        if not chosen:
            return
        normalized = os.path.normpath(chosen)
        if append:
            field_ref.set(append_dir_to_list_text(current, normalized))
        else:
            field_ref.set(normalized)

    def _build_poe_map_grid(
        self, parent: ttk.LabelFrame, grid_row: int, port_choices: list[str]
    ) -> None:
        header = ttk.Frame(parent)
        header.grid(
            row=grid_row, column=0, columnspan=4, sticky="we", padx=8, pady=(6, 2)
        )
        ttk.Label(
            header,
            text="PoE 端口 ↔ 板卡串口 / IP 映射（仅 1-4 口可控制上下电，5-6 为上联口）",
            foreground="#475569",
        ).pack(side="left")
        ttk.Button(
            header, text="刷新串口", command=self._refresh_poe_serial_choices
        ).pack(side="right")

        poe_grid = ttk.Frame(parent)
        poe_grid.grid(
            row=grid_row + 1, column=0, columnspan=4, sticky="we", padx=8, pady=(0, 6)
        )
        for idx, port_no in enumerate((1, 2, 3, 4)):
            sub_row = idx // 2
            sub_col = idx % 2
            cell = ttk.Frame(poe_grid)
            cell.grid(row=sub_row, column=sub_col, sticky="we", padx=4, pady=3)
            ttk.Label(cell, text=f"口 {port_no}  串口:").pack(
                side="left", padx=(0, 4)
            )
            s_var = tk.StringVar()
            combo = ttk.Combobox(
                cell,
                textvariable=s_var,
                values=port_choices,
                width=12,
                postcommand=self._refresh_poe_serial_choices,
            )
            combo.pack(side="left", padx=(0, 8))
            self._poe_serial_combos.append(combo)
            ttk.Label(cell, text="IP:").pack(side="left", padx=(0, 4))
            ip_var = tk.StringVar()
            ip_entry = ttk.Entry(cell, textvariable=ip_var, width=18)
            ip_entry.pack(side="left", fill="x", expand=True)
            self.poe_port_vars[port_no] = (
                s_var,
                _PlaceholderField(ip_entry, ip_var, "例如 192.168.1.10"),
            )
        for col in (0, 1):
            poe_grid.columnconfigure(col, weight=1)

    def _refresh_poe_serial_choices(self) -> None:
        choices = discover_serial_port_names()
        for combo in self._poe_serial_combos:
            combo.configure(values=choices)

    def _reload_form(self) -> None:
        self._load_form()
        if hasattr(self, "settings_status_var"):
            self.settings_status_var.set("已从配置文件重新加载")

    # ---------------- config form ---------------- #

    def _sync_runtime_snapshot(self) -> None:
        """Copy Tk StringVars into plain thread-safe Python attributes."""
        if not hasattr(self, "_runtime_lock"):
            return
        entries = getattr(self, "entries", {})
        port = self._current_port() if entries else None
        token = entries["token"].get() if "token" in entries else ""
        staging_dir = (
            entries["staging_dir"].get().strip()
            if "staging_dir" in entries
            else AppConfig().staging_dir
        )
        poe_raw = entries["poe_enabled"].get() if "poe_enabled" in entries else "禁用"
        if poe_raw == "启用":
            mapped = sum(
                1
                for s_var, ip_var in getattr(self, "poe_port_vars", {}).values()
                if s_var.get().strip() or ip_var.get().strip()
            )
            poe_summary = f"已启用 ({mapped}口)"
        else:
            poe_summary = "未启用"
        with self._runtime_lock:
            self._runtime_snapshot = {
                "port": port,
                "token": token,
                "staging_dir": staging_dir or AppConfig().staging_dir,
                "poe": poe_summary,
            }

    def _get_runtime_snapshot(self) -> tuple[int | None, str, str]:
        if not hasattr(self, "_runtime_lock"):
            return self._current_port(), "", AppConfig().staging_dir
        with self._runtime_lock:
            return (
                self._runtime_snapshot.get("port"),
                self._runtime_snapshot.get("token", ""),
                self._runtime_snapshot.get("staging_dir", AppConfig().staging_dir),
            )

    def _get_poe_snapshot(self) -> str:
        if not hasattr(self, "_runtime_lock"):
            return "未启用"
        with self._runtime_lock:
            return str(self._runtime_snapshot.get("poe", "未启用"))

    def _load_form(self) -> None:
        try:
            data = load_config_data(config_file())
        except (OSError, json.JSONDecodeError) as exc:
            messagebox.showerror("配置读取失败", str(exc))
            data = {}
        defaults = AppConfig()
        for key, _ in FORM_FIELDS:
            value = data.get(key, getattr(defaults, key, ""))
            if key in BOOL_FIELDS:
                self.entries[key].set("启用" if value else "禁用")
            elif key in LIST_FIELDS and isinstance(value, list):
                self.entries[key].set(", ".join(str(x) for x in value))
            else:
                self.entries[key].set(str(value))
        self.tunnel_text.delete("1.0", "end")
        self.tunnel_text.insert(
            "1.0", json.dumps(data.get("tunnel_forwards", []), ensure_ascii=False, indent=2)
        )
        by_port = {
            item.get("port"): item
            for item in (data.get("poe_ports") or [])
            if isinstance(item, dict)
        }
        for port_no, (s_var, ip_var) in self.poe_port_vars.items():
            entry = by_port.get(port_no, {})
            s_var.set(str(entry.get("serial", "")))
            ip_var.set(str(entry.get("ip", "")))
        self._refresh_poe_serial_choices()
        self._sync_runtime_snapshot()
        self._refresh_help()

    def _collect(self) -> dict[str, Any]:
        simple = {k: v.get() for k, v in self.entries.items()}
        poe_rows = {
            port_no: (s_var.get(), ip_var.get())
            for port_no, (s_var, ip_var) in self.poe_port_vars.items()
        }
        return build_config(
            simple,
            self.tunnel_text.get("1.0", "end"),
            load_config_data(config_file()),
            poe_ports_rows=poe_rows,
        )

    def _save(self) -> bool:
        try:
            data = self._collect()
            write_config(config_file(), data)
        except (ValueError, OSError) as exc:
            messagebox.showerror("配置无效", str(exc))
            return False
        self._sync_runtime_snapshot()
        self._refresh_help()
        self._append_log("[GUI] 配置已保存: %s\n" % config_file())
        if hasattr(self, "settings_status_var"):
            suffix = "（服务运行中，重启服务后生效）" if self._alive() else "（已保存）"
            self.settings_status_var.set(f"保存成功 {time.strftime('%H:%M:%S')} {suffix}")
        return True

    # ---------------- start / stop ---------------- #

    def _start(self) -> None:
        if self._alive():
            messagebox.showinfo("提示", "服务已在运行")
            return
        # 单实例约定：一台电脑只运行一个服务。端口已有监听（其他进程里
        # 的服务实例）时不重复启动，避免两个实例抢同一串口/端口。
        cfg_port = self._current_port()
        if cfg_port and probe_port(cfg_port):
            messagebox.showwarning(
                "端口被占用",
                f"端口 {cfg_port} 已有服务在监听——服务可能已在其他进程运行。"
                "单实例约定：一台电脑只运行一个服务，请先停止旧实例。",
            )
            return
        if not self._save():
            return

        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            self.proc = subprocess.Popen(
                server_command(),
                cwd=str(base_dir()),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                encoding="utf-8",
                errors="replace",
                **popen_server_kwargs(),
            )
        except OSError as exc:
            messagebox.showerror("启动失败", str(exc))
            return

        proc = self.proc

        def _pump() -> None:
            assert proc is not None and proc.stdout is not None
            for line in proc.stdout:
                self.log_queue.put(line)
            proc.stdout.close()
            self.log_queue.put(f"[GUI] 服务进程退出 (code={proc.returncode})\n")

        threading.Thread(target=_pump, daemon=True).start()
        self._append_log(
            f"[GUI] 启动: {' '.join(server_command())} (cwd={base_dir()})\n"
        )
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

    def _stop(self) -> None:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        send_graceful_stop(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover - unlikely
                pass
        self._append_log("[GUI] 服务已停止\n")
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")

    def _alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # ---------------- status ---------------- #

    def _status_loop(self) -> None:
        """Background probe loop: uses plain snapshots (no Tk StringVar reads)."""
        while not self.status_stop.wait(self.STATUS_MS / 1000):
            listening = False
            service = "已停止"
            if self._alive():
                service = "运行中"
            cfg_port, token, staging_dir = self._get_runtime_snapshot()
            if cfg_port and (listening := probe_port(cfg_port)):
                service = "运行中" if self._alive() else "端口被占用?"

            tftp = tunnel = "—"
            if listening and httpx is not None:
                tftp = self._probe_status(cfg_port, token, "tftp_control")
                tunnel = self._probe_status(cfg_port, token, "tunnel_control")
            ports = list_serial_ports()
            streams = discover_interaction_streams(staging_dir)
            last_client = read_last_client_id(staging_dir)
            self.status_queue.put({
                "status": {
                    "service": service,
                    "port": f"{cfg_port} {'监听中' if listening else '未监听'}"
                            if cfg_port else "—",
                    "tftp": tftp,
                    "tunnel": tunnel,
                    "serial": ", ".join(ports) if ports else "无",
                    "poe": self._get_poe_snapshot(),
                },
                "streams": streams,
                "last_client": last_client,
            })

    def _current_port(self) -> int | None:
        try:
            return int(self.entries["port"].get().strip())
        except ValueError:
            return None

    @staticmethod
    def _probe_status(port: int, token: str, tool: str) -> str:
        """Query a status tool over MCP; map its payload to a short label."""
        try:
            result = mcp_call(port, token, tool, {"action": "status"})
        except Exception:
            return "取不到"
        if not isinstance(result, dict):
            return "取不到"
        if tool == "tftp_control":
            return "运行" if result.get("running") else "未运行"
        return "已连接" if result.get("transport_active") else "未连接"

    def _drain_status(self) -> None:
        self._sync_runtime_snapshot()
        try:
            while True:
                payload = self.status_queue.get_nowait()
                if "status" in payload:
                    for key, value in payload["status"].items():
                        if key in self.status_vars:
                            self.status_vars[key].set(value)
                        lbl = getattr(self, "_status_labels", {}).get(key)
                        if lbl is not None:
                            lbl.configure(foreground=status_foreground(key, value))
                else:
                    for key, value in payload.items():
                        if key in self.status_vars:
                            self.status_vars[key].set(value)
                        lbl = getattr(self, "_status_labels", {}).get(key)
                        if lbl is not None:
                            lbl.configure(foreground=status_foreground(key, value))
                if "streams" in payload:
                    streams: list[tuple[str, Path]] = payload["streams"]
                    self._streams_map = dict(streams)
                    choices = [self.STDOUT_STREAM, *[name for name, _ in streams]]
                    self.stream_combo.configure(values=tuple(choices))
                if "last_client" in payload:
                    self.client_id_var.set(payload["last_client"])
        except queue.Empty:
            pass
        if self._alive():
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
        else:
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
        self.root.after(self.STATUS_MS, self._drain_status)

    # ---------------- log & stream viewer ---------------- #

    def _on_stream_selected(self, _event=None) -> None:
        selected = self.stream_var.get()
        if selected == self._current_stream:
            return
        self._current_stream = selected
        self._stream_offset = 0
        self._set_log_content("")
        if selected == self.STDOUT_STREAM:
            if self._stdout_history:
                self._insert_log_text("".join(self._stdout_history))
        else:
            self._poll_active_stream()

    def _poll_active_stream(self) -> bool:
        if self._current_stream == self.STDOUT_STREAM:
            return False
        path = self._streams_map.get(self._current_stream)
        if path is None:
            return False
        text, new_off = read_log_incremental(path, self._stream_offset)
        self._stream_offset = new_off
        if text:
            self._insert_log_text(text)
            return True
        return False

    def _drain_log(self) -> None:
        got = False
        try:
            while True:
                line = self.log_queue.get_nowait()
                clean = ANSI_RE.sub("", line)
                if hasattr(self, "_stdout_history"):
                    self._stdout_history.append(clean)
                if getattr(self, "_current_stream", self.STDOUT_STREAM) == self.STDOUT_STREAM:
                    self._insert_log_text(clean)
                    got = True
        except queue.Empty:
            pass
        if getattr(self, "_current_stream", self.STDOUT_STREAM) != self.STDOUT_STREAM:
            if self._poll_active_stream():
                got = True
        if got:
            self.log_text.see("end")
        self.root.after(self.POLL_MS, self._drain_log)

    def _set_log_content(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        if text:
            self.log_text.insert("1.0", text)
        self.log_text.configure(state="disabled")

    def _insert_log_text(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line)
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > 5000:
            self.log_text.delete("1.0", f"{line_count - 4000}.0")
        self.log_text.configure(state="disabled")

    def _append_log(self, line: str) -> None:
        clean = ANSI_RE.sub("", line)
        if hasattr(self, "_stdout_history"):
            self._stdout_history.append(clean)
        if getattr(self, "_current_stream", self.STDOUT_STREAM) == self.STDOUT_STREAM:
            self._insert_log_text(clean)

    def _clear_log(self) -> None:
        if hasattr(self, "_stdout_history") and getattr(
            self, "_current_stream", self.STDOUT_STREAM
        ) == self.STDOUT_STREAM:
            self._stdout_history.clear()
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # ---------------- shutdown ---------------- #

    def _on_close(self) -> None:
        self.status_stop.set()
        if self._alive():
            if not messagebox.askyesno(
                "退出", "服务正在运行，退出将停止服务。继续？"
            ):
                return
            self._stop()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    try:
        ttk.Style(root).theme_use("vista")
    except tk.TclError:
        pass
    ControlPanel(root)
    root.mainloop()


if __name__ == "__main__":
    main()

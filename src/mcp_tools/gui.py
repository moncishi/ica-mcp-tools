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
import socket
import subprocess
import sys
import threading
from dataclasses import fields
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import messagebox, ttk

from mcp_tools.config import AppConfig

try:
    import httpx
except ImportError:  # pragma: no cover - httpx is a hard dependency
    httpx = None

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\[[0-9;?]*[A-Za-z]")

INT_FIELDS = frozenset(
    {"port", "serial_rx_max_mb", "serial_default_baud", "reconnect_interval_s"}
)

# (key, label) shown in the form, in display order.
# plugin_scan_path 不在表单：内部实现细节（相对 dependency 解析），
# build_config 保存时会保留 config 文件里的原值。
FORM_FIELDS: tuple[tuple[str, str], ...] = (
    ("port", "端口"),
    ("token", "鉴权 token (空=不鉴权)"),
    ("work_dir", "文件交换目录"),
    ("tftpd32_dir", "tftpd32 目录"),
    ("server_host", "构建服务器"),
    ("server_user", "服务器用户"),
    ("serial_rx_max_mb", "串口缓冲 MB"),
    ("serial_default_baud", "默认波特率"),
    ("reconnect_interval_s", "隧道重连间隔(s)"),
)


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
    return data if isinstance(data, dict) else {}


def build_config(
    simple: dict[str, str],
    tunnel_forwards_text: str,
    base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge form values into a full config dict and validate it.

    Raises ``ValueError`` on bad integers, bad tunnel JSON or invalid
    ``AppConfig`` values.  Unknown keys from *base* are preserved.
    """
    data: dict[str, Any] = dict(base or {})
    for key, raw in simple.items():
        raw = raw.strip() if isinstance(raw, str) else raw
        if key in INT_FIELDS:
            try:
                data[key] = int(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} 必须是整数: {raw!r}") from exc
        else:
            data[key] = raw

    try:
        forwards = json.loads(tunnel_forwards_text or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError(f"tunnel_forwards 不是合法 JSON: {exc}") from exc
    if not isinstance(forwards, list):
        raise ValueError("tunnel_forwards 必须是 JSON 数组")
    data["tunnel_forwards"] = forwards

    known = {f.name for f in fields(AppConfig)}
    AppConfig(**{k: v for k, v in data.items() if k in known})
    return data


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


# ---------------------------------------------------------------------- #
#  GUI
# ---------------------------------------------------------------------- #

class ControlPanel:
    POLL_MS = 100      # log drain
    STATUS_MS = 2000   # status refresh

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.proc: subprocess.Popen | None = None
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.status_queue: queue.Queue[dict] = queue.Queue()
        self.status_stop = threading.Event()
        self.entries: dict[str, tk.StringVar] = {}

        root.title("ica-mcp-server 控制台")
        root.geometry("880x740")
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._set_icon(root)

        # Tab bar: Help leftmost, the console stays the working tab.
        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True)
        self.help_tab = ttk.Frame(notebook)
        self.console = ttk.Frame(notebook)
        notebook.add(self.help_tab, text="  帮助  ")
        notebook.add(self.console, text="  控制台  ")
        notebook.select(self.console)

        self._build_help(self.help_tab)
        self._build_status()
        self._build_form()
        self._build_buttons()
        self._build_log()

        self._load_form()
        self._status_thread = threading.Thread(
            target=self._status_loop, daemon=True
        )
        self._status_thread.start()
        root.after(self.POLL_MS, self._drain_log)
        root.after(self.STATUS_MS, self._drain_status)

    # ---------------- UI construction ---------------- #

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
        """Help tab: version, release date and where things live."""
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True, padx=16, pady=14)
        ttk.Label(wrap, text="ica-mcp-server 控制台", font=("", 12, "bold")).pack(
            anchor="w"
        )
        ttk.Label(
            wrap,
            text="串口 / SSH 板卡调试 MCP 服务的本地控制台。",
            foreground="#555",
        ).pack(anchor="w", pady=(2, 12))
        grid = ttk.Frame(wrap)
        grid.pack(anchor="w")
        for row, (key, value) in enumerate(about_info()):
            ttk.Label(grid, text=f"{key}：", foreground="#555").grid(
                row=row, column=0, sticky="e", padx=(0, 10), pady=2
            )
            ttk.Label(grid, text=value).grid(
                row=row, column=1, sticky="w", pady=2
            )
        ttk.Label(
            wrap, text="工具接口说明见 MCP-TOOLS.md。", foreground="#555"
        ).pack(anchor="w", pady=(12, 0))

    def _build_status(self) -> None:
        frame = ttk.LabelFrame(self.console, text="状态")
        frame.pack(fill="x", padx=8, pady=(8, 4))
        self.status_vars: dict[str, tk.StringVar] = {}
        labels = (
            ("service", "服务"),
            ("port", "端口"),
            ("tftp", "TFTP"),
            ("tunnel", "隧道"),
            ("serial", "串口"),
        )
        for i, (key, caption) in enumerate(labels):
            ttk.Label(frame, text=f"{caption}:").grid(
                row=0, column=i * 2, sticky="e", padx=(8, 2), pady=4
            )
            var = tk.StringVar(value="检测中…")
            self.status_vars[key] = var
            ttk.Label(frame, textvariable=var, foreground="#555").grid(
                row=0, column=i * 2 + 1, sticky="w", padx=(0, 8), pady=4
            )
        for i in range(len(labels) * 2):
            frame.columnconfigure(i, weight=1 if i % 2 else 0)

    def _build_form(self) -> None:
        frame = ttk.LabelFrame(self.console, text="配置 (config/mcp-server.config.json，保存后重启服务生效)")
        frame.pack(fill="both", padx=8, pady=4)
        for row, (key, caption) in enumerate(FORM_FIELDS):
            ttk.Label(frame, text=caption).grid(
                row=row // 2, column=(row % 2) * 2,
                sticky="e", padx=(8, 4), pady=3,
            )
            var = tk.StringVar()
            self.entries[key] = var
            entry = ttk.Entry(frame, textvariable=var, width=44)
            entry.grid(row=row // 2, column=(row % 2) * 2 + 1,
                       sticky="we", padx=(0, 12), pady=3)
        for col in (1, 3):
            frame.columnconfigure(col, weight=1)

        ttk.Label(frame, text="隧道转发表 (JSON 数组)").grid(
            row=len(FORM_FIELDS) // 2 + 1, column=0, sticky="ne",
            padx=(8, 4), pady=3,
        )
        self.tunnel_text = tk.Text(frame, height=4, width=44,
                                   font=("Consolas", 9))
        self.tunnel_text.grid(
            row=len(FORM_FIELDS) // 2 + 1, column=1, columnspan=3,
            sticky="we", padx=(0, 12), pady=3,
        )

    def _build_buttons(self) -> None:
        frame = ttk.Frame(self.console)
        frame.pack(fill="x", padx=8, pady=4)
        ttk.Button(frame, text="保存配置", command=self._save).pack(
            side="left", padx=(0, 6)
        )
        self.start_btn = ttk.Button(frame, text="启动服务", command=self._start)
        self.start_btn.pack(side="left", padx=(0, 6))
        self.stop_btn = ttk.Button(frame, text="停止服务", command=self._stop,
                                   state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 6))
        ttk.Button(frame, text="清空日志", command=self._clear_log).pack(
            side="left"
        )

    def _build_log(self) -> None:
        frame = ttk.LabelFrame(self.console, text="服务日志")
        frame.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        self.log_text = tk.Text(frame, height=16, state="disabled",
                                font=("Consolas", 9), wrap="none")
        scroll = ttk.Scrollbar(frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True)

    # ---------------- config form ---------------- #

    def _load_form(self) -> None:
        try:
            data = load_config_data(config_file())
        except (OSError, json.JSONDecodeError) as exc:
            messagebox.showerror("配置读取失败", str(exc))
            data = {}
        defaults = AppConfig()
        for key, _ in FORM_FIELDS:
            value = data.get(key, getattr(defaults, key, ""))
            self.entries[key].set(str(value))
        self.tunnel_text.delete("1.0", "end")
        self.tunnel_text.insert(
            "1.0", json.dumps(data.get("tunnel_forwards", []), ensure_ascii=False, indent=2)
        )

    def _collect(self) -> dict[str, Any]:
        simple = {k: v.get() for k, v in self.entries.items()}
        return build_config(
            simple, self.tunnel_text.get("1.0", "end"), load_config_data(config_file())
        )

    def _save(self) -> bool:
        try:
            data = self._collect()
            write_config(config_file(), data)
        except (ValueError, OSError) as exc:
            messagebox.showerror("配置无效", str(exc))
            return False
        self._append_log("[GUI] 配置已保存: %s\n" % config_file())
        return True

    # ---------------- start / stop ---------------- #

    def _start(self) -> None:
        if self._alive():
            messagebox.showinfo("提示", "服务已在运行")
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
            )
        except OSError as exc:
            messagebox.showerror("启动失败", str(exc))
            return

        def _pump() -> None:
            assert self.proc is not None and self.proc.stdout is not None
            for line in self.proc.stdout:
                self.log_queue.put(line)
            self.proc.stdout.close()
            self.log_queue.put(f"[GUI] 服务进程退出 (code={self.proc.returncode})\n")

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
        proc.terminate()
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
        """Background probe loop: posts a status dict every STATUS_MS."""
        while not self.status_stop.wait(self.STATUS_MS / 1000):
            listening = False
            service = "已停止"
            if self._alive():
                service = "运行中"
            cfg_port = self._current_port()
            if cfg_port and (listening := probe_port(cfg_port)):
                service = "运行中" if self._alive() else "端口被占用?"

            tftp = tunnel = "—"
            if listening and httpx is not None:
                token = self.entries["token"].get()
                tftp = self._probe_status(cfg_port, token, "tftp_control")
                tunnel = self._probe_status(cfg_port, token, "tunnel_control")
            ports = list_serial_ports()
            self.status_queue.put({
                "service": service,
                "port": f"{cfg_port} {'监听中' if listening else '未监听'}"
                        if cfg_port else "—",
                "tftp": tftp,
                "tunnel": tunnel,
                "serial": ", ".join(ports) if ports else "无",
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
        try:
            while True:
                state = self.status_queue.get_nowait()
                for key, value in state.items():
                    self.status_vars[key].set(value)
        except queue.Empty:
            pass
        if self._alive():
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
        else:
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
        self.root.after(self.STATUS_MS, self._drain_status)

    # ---------------- log ---------------- #

    def _drain_log(self) -> None:
        got = False
        try:
            while True:
                self._append_log(self.log_queue.get_nowait())
                got = True
        except queue.Empty:
            pass
        if got:
            self.log_text.see("end")
        self.root.after(self.POLL_MS, self._drain_log)

    def _append_log(self, line: str) -> None:
        line = ANSI_RE.sub("", line)
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line)
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > 5000:
            self.log_text.delete("1.0", f"{line_count - 4000}.0")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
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

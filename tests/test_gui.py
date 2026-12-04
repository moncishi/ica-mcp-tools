"""Tests for GUI pure helpers (no Tk window needed)."""

from __future__ import annotations

import json
import queue
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mcp_tools import gui


def test_base_dir_dev_is_repo_root():
    assert (gui.base_dir() / "pyproject.toml").exists()


def test_config_file_under_base_dir():
    assert gui.config_file() == gui.base_dir() / "config" / "mcp-server.config.json"


def test_server_command_dev_mode():
    assert gui.server_command() == [sys.executable, "-m", "mcp_tools.server"]


def test_build_config_parses_ints_and_forwards(tmp_path):
    data = gui.build_config(
        {"port": "8080", "server_host": "10.0.0.9",
         "serial_default_baud": "9600", "reconnect_interval_s": "30"},
        '[{"local_port": 10022, "target_host": "192.168.1.5", "target_port": 22}]',
    )
    assert data["port"] == 8080
    assert data["serial_default_baud"] == 9600
    assert data["reconnect_interval_s"] == 30
    assert data["server_host"] == "10.0.0.9"
    assert data["tunnel_forwards"][0]["local_port"] == 10022


def test_build_config_parses_bool_field():
    """relay_enabled 下拉值 → 布尔（GUI 表单新增的公网中转开关）。"""
    assert gui.build_config({"relay_enabled": "启用"}, "[]")["relay_enabled"] is True
    assert gui.build_config({"relay_enabled": "禁用"}, "[]")["relay_enabled"] is False
    assert gui.build_config({"relay_enabled": ""}, "[]")["relay_enabled"] is False


def test_build_config_preserves_tftp_backend_choice():
    """tftp_backend 下拉值（builtin / tftpd32）原样保留。"""
    assert gui.build_config({"tftp_backend": "builtin"}, "[]")["tftp_backend"] == "builtin"
    assert gui.build_config({"tftp_backend": "tftpd32"}, "[]")["tftp_backend"] == "tftpd32"


def test_build_poe_ports_and_bool_field():
    """poe_enabled 与 1-4 口映射表能正确序列化并校验，未传时保留 base 原值。"""
    assert gui.build_config({"poe_enabled": "启用"}, "[]")["poe_enabled"] is True
    rows = {
        1: (" COM3 ", "192.168.1.10"),
        2: ("", ""),
        3: ("COM5", ""),
        4: ("", "192.168.1.13"),
    }
    data = gui.build_config(
        {"poe_enabled": "启用", "poe_host": "192.168.1.100"},
        "[]",
        poe_ports_rows=rows,
    )
    assert data["poe_ports"] == [
        {"port": 1, "serial": "COM3", "ip": "192.168.1.10"},
        {"port": 3, "serial": "COM5", "ip": ""},
        {"port": 4, "serial": "", "ip": "192.168.1.13"},
    ]
    preserved = gui.build_config(
        {"port": "3456"},
        "[]",
        base={"poe_ports": [{"port": 2, "serial": "COM9", "ip": "192.168.1.20"}]},
    )
    assert preserved["poe_ports"] == [{"port": 2, "serial": "COM9", "ip": "192.168.1.20"}]


def test_build_config_preserves_unknown_keys():
    data = gui.build_config({"port": "3456"}, "[]", base={"legacy_key": 1})
    assert data["legacy_key"] == 1


def test_build_config_rejects_bad_int():
    with pytest.raises(ValueError, match="port"):
        gui.build_config({"port": "abc"}, "[]")


def test_build_config_rejects_bad_tunnel_json():
    with pytest.raises(ValueError, match="JSON"):
        gui.build_config({}, "{not json")


def test_build_config_rejects_invalid_appconfig():
    # port out of range → AppConfig.__post_init__ raises ValueError
    with pytest.raises(ValueError):
        gui.build_config({"port": "70000"}, "[]")


def test_write_and_load_roundtrip(tmp_path):
    path = tmp_path / "cfg" / "mcp-server.config.json"
    payload = {"port": 9999, "server_user": "tester",
               "tunnel_forwards": [], "note": "保留在文件里的未知键"}
    gui.write_config(path, payload)
    assert gui.load_config_data(path) == payload
    # utf-8 no BOM, human readable
    raw = path.read_text(encoding="utf-8")
    assert "保留在文件里的未知键" in raw


def test_load_config_data_missing_file(tmp_path):
    assert gui.load_config_data(tmp_path / "absent.json") == {}


def test_parse_sse_extracts_json():
    text = (
        "event: message\n"
        'data: {"jsonrpc": "2.0", "id": 1, "result": {"ok": true}}\n'
        "\n"
    )
    assert gui.parse_sse(text)["result"]["ok"] is True


def test_parse_sse_returns_none_on_garbage():
    assert gui.parse_sse("data: not-json\n") is None


def test_extract_tool_result_structured():
    payload = {"result": {"structuredContent": {"running": True},
                          "content": []}}
    assert gui.extract_tool_result(payload) == {"running": True}


def test_extract_tool_result_text_content():
    payload = {"result": {"content": [{"type": "text",
                                       "text": '{"in_use": false}'}]}}
    assert gui.extract_tool_result(payload) == {"in_use": False}


def test_probe_port_closed_is_false(tmp_path):
    # Port 1 (tcpmux) is essentially never listening locally.
    assert gui.probe_port(1) is False


def test_about_info_shows_version_and_date():
    """Help tab facts come from the package metadata."""
    from mcp_tools import __release_date__, __version__

    info = dict(gui.about_info())
    assert info["版本号"] == __version__
    assert info["发布时间"] == __release_date__
    assert info["Python"]
    assert info["程序目录"]
    assert info["配置文件"].endswith("mcp-server.config.json")


class _FakeStdout:
    """Iterable stdout stand-in that records close()."""

    def __init__(self, lines):
        self._lines = list(lines)
        self.closed = False

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        self.closed = True


class _FakePopen:
    def __init__(self, lines, returncode=0):
        self.stdout = _FakeStdout(lines)
        self.returncode = returncode


def _make_panel() -> gui.ControlPanel:
    panel = object.__new__(gui.ControlPanel)
    panel.log_queue = queue.Queue()
    panel.status_queue = queue.Queue()
    panel.status_stop = threading.Event()
    panel.proc = None
    panel.start_btn = MagicMock()
    panel.stop_btn = MagicMock()
    return panel


def test_old_pump_does_not_touch_new_process():
    """旧 pump 线程只读/关它创建时的 proc，不碰后来替换的新 proc 的 stdout。"""
    panel = _make_panel()
    old_proc = _FakePopen(["old line 1\n", "old line 2\n"])
    new_proc = _FakePopen(["new line\n"])

    with (
        patch.object(panel, "_alive", return_value=False),
        patch.object(panel, "_current_port", return_value=None),
        patch.object(panel, "_save", return_value=True),
        patch.object(panel, "_append_log"),
        patch("mcp_tools.gui.subprocess.Popen", return_value=old_proc),
        patch("mcp_tools.gui.threading.Thread") as thread_cls,
    ):
        panel._start()
        pump = thread_cls.call_args.kwargs["target"]

    # 模拟 stop→start：self.proc 被换成新进程，旧 pump 仍应只碰旧对象
    panel.proc = new_proc
    pump()

    assert old_proc.stdout.closed
    assert not new_proc.stdout.closed
    lines = []
    while not panel.log_queue.empty():
        lines.append(panel.log_queue.get_nowait())
    assert lines == ["old line 1\n", "old line 2\n", "[GUI] 服务进程退出 (code=0)\n"]


def test_build_config_syncs_relay_local_port_and_token():
    """Saving config aligns loopback relay_local_url port and relay_local_token."""
    data = gui.build_config(
        {"port": "4567", "token": "my-secret"},
        "[]",
        base={
            "relay_local_url": "http://127.0.0.1:3456/mcp",
            "relay_local_token": "old-tok",
        },
    )
    assert data["relay_local_url"] == "http://127.0.0.1:4567/mcp"
    assert data["relay_local_token"] == "my-secret"

    # Non-loopback host stays intact
    remote = gui.build_config(
        {"port": "4567", "token": "tok2"},
        "[]",
        base={"relay_local_url": "http://192.168.1.50:9000/mcp"},
    )
    assert remote["relay_local_url"] == "http://192.168.1.50:9000/mcp"
    assert remote["relay_local_token"] == "tok2"


def test_discover_streams_and_read_incremental(tmp_path):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    audit = logs_dir / "20261126_150000_42_audit.log"
    com3 = logs_dir / "20261126_150000_42_serial_COM3.log"
    # Write bytes: the real writer (interaction_log._write_line) opens in "ab"
    # mode and never translates newlines.  Path.write_text would turn "\n" into
    # "\r\n" on Windows, testing a format the product never produces.
    audit.write_bytes(b"2026-11-26 15:00:00.000 [AUDIT] client=devin-9 tool=host_status\n")
    com3.write_bytes(b"line1\n")

    streams = gui.discover_interaction_streams(tmp_path)
    assert [name for name, _ in streams] == ["Agent 审计", "serial_COM3"]
    assert gui.read_last_client_id(tmp_path) == "devin-9"

    chunk1, off1 = gui.read_log_incremental(com3, 0)
    assert chunk1 == "line1\n"
    com3.write_bytes(b"line1\nline2\n")
    chunk2, off2 = gui.read_log_incremental(com3, off1)
    assert chunk2 == "line2\n"
    assert off2 > off1

    # Shrink/rotate resets offset cleanly
    com3.write_bytes(b"new\n")
    chunk3, off3 = gui.read_log_incremental(com3, off2)
    assert chunk3 == "new\n"
    assert off3 == 4


def test_status_loop_uses_snapshot_without_reading_stringvars(tmp_path):
    """_status_loop must never call entries[...].get() from background thread."""
    panel = _make_panel()
    panel._runtime_lock = threading.Lock()
    panel._runtime_snapshot = {"port": 1, "token": "t", "staging_dir": str(tmp_path)}

    bad_var = MagicMock()
    bad_var.get.side_effect = AssertionError("background thread must not read StringVar")
    panel.entries = {"port": bad_var, "token": bad_var, "staging_dir": bad_var}

    def _stop_soon(_delay):
        if panel.status_stop.is_set():
            return True
        panel.status_stop.set()
        return False

    with (
        patch.object(panel.status_stop, "wait", side_effect=_stop_soon),
        patch("mcp_tools.gui.probe_port", return_value=False),
        patch("mcp_tools.gui.list_serial_ports", return_value=["COM3"]),
    ):
        panel._status_loop()

    bad_var.get.assert_not_called()
    item = panel.status_queue.get_nowait()
    assert item["status"]["serial"] == "COM3"


def test_stop_sends_graceful_stop_before_kill():
    import subprocess

    panel = _make_panel()
    proc = MagicMock()
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("cmd", 5), None]
    panel.proc = proc

    with (
        patch("mcp_tools.gui.send_graceful_stop") as graceful,
        patch.object(panel, "_append_log"),
    ):
        panel._stop()

    graceful.assert_called_once_with(proc)
    proc.kill.assert_called_once()


def test_settings_groups_cover_all_form_fields_without_overlap():
    grouped = [key for _, keys in gui.SETTINGS_GROUPS for key in keys]
    form_keys = [key for key, _ in gui.FORM_FIELDS]
    assert len(grouped) == len(set(grouped))
    assert set(grouped) == set(form_keys)


def test_status_foreground_semantics():
    assert gui.status_foreground("service", "运行中") == "#15803d"
    assert gui.status_foreground("port", "3456 监听中") == "#15803d"
    assert gui.status_foreground("poe", "已启用 (2口)") == "#15803d"
    assert gui.status_foreground("port", "端口被占用?") == "#b91c1c"
    assert gui.status_foreground("tunnel", "取不到") == "#b91c1c"
    assert gui.status_foreground("serial", "COM3, COM4") == "#0f766e"
    assert gui.status_foreground("service", "已停止") == "#64748b"


def test_mcp_call_sets_internal_probe_client_id():
    resp = MagicMock()
    resp.headers = {"content-type": "application/json"}
    resp.json.return_value = {"result": {"structuredContent": {"running": False}}}

    with patch.object(gui.httpx, "post", return_value=resp) as post:
        out = gui.mcp_call(3456, "tok", "tftp_control", {"action": "status"})

    assert out == {"running": False}
    headers = post.call_args.kwargs["headers"]
    assert headers["X-Client-ID"] == gui.PROBE_CLIENT_ID
    assert headers["X-MCP-Token"] == "tok"


def test_derive_connection_info_named_device():
    info = gui.derive_connection_info(
        {
            "port": 4567,
            "token": "secret123",
            "relay_worker_url": "wss://dc.monci.top/device/connect",
            "relay_name": "a003721",
        }
    )
    assert info["origin"] == "https://dc.monci.top"
    assert info["has_worker_url"] == "1"
    assert info["device_id"] == "a003721"
    assert info["server_name"] == "Ica-mcp-a003721"
    assert info["public_mcp_url"] == "https://dc.monci.top/d/a003721/mcp"
    assert info["health_url"] == "https://dc.monci.top/health?deviceId=a003721"
    assert info["admin_url"] == "https://dc.monci.top/admin"
    assert info["authorize_url"] == "https://dc.monci.top/authorize"
    assert info["token_url"] == "https://dc.monci.top/token"
    assert info["local_mcp_url"] == "http://127.0.0.1:4567/mcp"
    assert "X-MCP-Token" in info["local_token_hint"]


def test_derive_connection_info_default_and_empty_worker():
    default_info = gui.derive_connection_info(
        {"relay_worker_url": "ws://localhost:8787/device/connect", "relay_name": ""}
    )
    assert default_info["origin"] == "http://localhost:8787"
    assert default_info["server_name"] == "Ica-mcp-default"
    assert default_info["public_mcp_url"] == "http://localhost:8787/mcp"
    assert default_info["health_url"] == "http://localhost:8787/health?deviceId=default"

    empty_info = gui.derive_connection_info({})
    assert empty_info["has_worker_url"] == "0"
    assert empty_info["public_mcp_url"] == "https://<worker域名>/mcp"


def test_build_connection_guide_contains_derived_urls_and_oauth():
    guide = gui.build_connection_guide(
        {
            "relay_worker_url": "wss://dc.monci.top/device/connect",
            "relay_name": "a003721",
        }
    )
    assert "Ica-mcp-a003721" in guide
    assert "https://dc.monci.top/d/a003721/mcp" in guide
    assert "https://dc.monci.top/health?deviceId=a003721" in guide
    assert "https://dc.monci.top/admin" in guide
    assert "Streamable HTTP" in guide
    assert "https://dc.monci.top/authorize" in guide
    assert "https://dc.monci.top/token" in guide
    assert "STATIC_CLIENTS_JSON" in guide


def test_build_settings_creates_tunnel_text_and_poe_port_vars():
    panel = _make_panel()
    panel.settings_tab = MagicMock()
    panel.entries = {}
    panel._reload_form = MagicMock()
    panel._save = MagicMock()

    with (
        patch.object(gui, "tk"),
        patch.object(gui, "ttk"),
        patch.object(gui, "discover_serial_port_names", return_value=["COM3"]),
    ):
        panel._build_settings()

    assert hasattr(panel, "tunnel_text")
    assert set(panel.poe_port_vars.keys()) == {1, 2, 3, 4}
    assert set(panel.entries.keys()) == {k for k, _ in gui.FORM_FIELDS}


def test_gui_migrates_legacy_work_dir(tmp_path):
    cfg_path = tmp_path / "mcp-server.config.json"
    cfg_path.write_text(json.dumps({"work_dir": r"D:\legacy-dir"}), encoding="utf-8")

    raw = gui.load_config_data(cfg_path)
    assert raw["staging_dir"] == r"D:\legacy-dir"

    built = gui.build_config(
        {"staging_dir": r"D:\new-staging", "port": "3456"},
        "[]",
        base=raw,
    )
    assert built["staging_dir"] == r"D:\new-staging"
    assert "work_dir" not in built


def test_placeholder_field_hides_hint_from_get_and_toggles_on_focus():
    class _FakeVar:
        def __init__(self):
            self.value = ""
        def get(self):
            return self.value
        def set(self, v):
            self.value = v

    class _FakeEntry:
        def __init__(self):
            self.bindings = {}
            self.last_cfg = {}
        def bind(self, event, cb, add=None):
            self.bindings[event] = cb
        def configure(self, **kwargs):
            self.last_cfg.update(kwargs)

    var = _FakeVar()
    entry = _FakeEntry()
    field = gui._PlaceholderField(entry, var, "wss://<worker>/device/connect")

    # Initial state: displays placeholder in widget, but get() returns ""
    assert var.get() == "wss://<worker>/device/connect"
    assert field.get() == ""
    assert entry.last_cfg["foreground"] == gui._PlaceholderField.PLACEHOLDER_FG

    # FocusIn clears placeholder for user typing
    entry.bindings["<FocusIn>"](None)
    assert var.get() == ""
    assert field.get() == ""
    assert entry.last_cfg["foreground"] == gui._PlaceholderField.NORMAL_FG

    # FocusOut when empty restores placeholder
    entry.bindings["<FocusOut>"](None)
    assert var.get() == "wss://<worker>/device/connect"
    assert field.get() == ""

    # Setting a real value disables placeholder
    field.set("wss://dc.example.com/device/connect")
    assert var.get() == "wss://dc.example.com/device/connect"
    assert field.get() == "wss://dc.example.com/device/connect"
    assert entry.last_cfg["foreground"] == gui._PlaceholderField.NORMAL_FG

    # Clearing via set("") restores placeholder
    field.set("")
    assert var.get() == "wss://<worker>/device/connect"
    assert field.get() == ""


def test_field_placeholders_tooltips_and_clean_dropdown_labels():
    form_keys = {k for k, _ in gui.FORM_FIELDS}
    dropdown_keys = set(gui.BOOL_FIELDS) | set(gui.CHOICE_FIELDS)
    input_keys = form_keys - dropdown_keys

    # Every input field has a placeholder, no dropdown has a placeholder
    assert set(gui.FIELD_PLACEHOLDERS) == input_keys
    assert set(gui.FIELD_TOOLTIPS) == form_keys

    # Dropdown labels stay concise without parenthetical descriptors
    for key, label in gui.FORM_FIELDS:
        if key in dropdown_keys:
            assert "(" not in label and "（" not in label, f"{key}: {label}"


def test_build_config_parses_readonly_allowed_dirs_and_tunnel_grouping():
    data = gui.build_config(
        {"readonly_allowed_dirs": r"D:\projA, D:\projB; E:\logs"},
        "[]",
    )
    assert data["readonly_allowed_dirs"] == [r"D:\projA", r"D:\projB", r"E:\logs"]

    tunnel_groups = [keys for _, keys in gui.SETTINGS_GROUPS if "relay_enabled" in keys]
    assert len(tunnel_groups) == 1
    assert "reconnect_interval_s" in tunnel_groups[0]


def test_gui_load_config_data_normalizes_worker_aliases(tmp_path):
    cfg_path = tmp_path / "mcp-server.config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "worker_ws_url": "wss://dc.example.com/device/connect",
                "device_token": "tok-abc",
                "device_id": "lab01",
            }
        ),
        encoding="utf-8",
    )
    raw = gui.load_config_data(cfg_path)
    assert raw["relay_worker_url"] == "wss://dc.example.com/device/connect"
    assert raw["relay_token"] == "tok-abc"
    assert raw["relay_name"] == "lab01"


def test_append_dir_to_list_text_and_project_dir_picker():
    import os

    assert "project_dir" in gui.DIR_PICKER_FIELDS
    assert "staging_dir" in gui.DIR_PICKER_FIELDS
    assert "readonly_allowed_dirs" in gui.DIR_APPEND_FIELDS

    norm_a = os.path.normpath("/tmp/proj_a")
    norm_b = os.path.normpath("/tmp/proj_b")

    out = gui.append_dir_to_list_text("", "/tmp/proj_a")
    assert out == norm_a
    out = gui.append_dir_to_list_text(out, "/tmp/proj_b")
    assert out == f"{norm_a}, {norm_b}"
    # Duplicate ignored
    out = gui.append_dir_to_list_text(out, "/tmp/proj_a")
    assert out == f"{norm_a}, {norm_b}"

    built = gui.build_config({"project_dir": "/tmp/proj_a", "port": "3456"}, "[]")
    assert built["project_dir"] == "/tmp/proj_a"

"""Tests for TP-LINK TL-SG2206LP PoE switch client and poe_control MCP tool."""

from __future__ import annotations

import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "extensions") not in sys.path:
    sys.path.insert(0, str(ROOT / "extensions"))

import sc_board  # noqa: E402
from sc_board import poe_switch  # noqa: E402
from sc_board.poe_switch import TPLinkSwitch, security_encode  # noqa: E402

from mcp_tools.config import AppConfig, set_config  # noqa: E402


def test_security_encode_matches_verified_tplink_vector():
    assert security_encode("123456") == "0KcgeXhc9TefbwK"


class _SwitchState:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, list[str]]]] = []
        self.logged_in = False
        self.logouts = 0
        self.poe_state = [1, 0, 1, 0]
        self.pstatus = [2, 0, 2, 0]
        self.cycled: list[int] = []


def _start_fake_switch():
    state = _SwitchState()
    expected_pw = security_encode("123456")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def _send(self, code: int, body: str, cookie: str | None = None):
            raw = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            state.requests.append(("GET", self.path, {}))
            if self.path == "/":
                html = "<script>var g_tid=987654;</script>" if state.logged_in else "login"
                self._send(200, html)
                return
            if self.path == "/Logout.htm":
                state.logged_in = False
                state.logouts += 1
                self._send(200, "bye")
                return
            if self.path == "/PoeConfigRpm.htm":
                html = (
                    "system_power_limit: 650, system_power_consumption: 124, system_power_remain: 526, "
                    f"state: [{','.join(map(str, state.poe_state))}], "
                    "priority: [0,1,2,2], powerlimit: [300,300,300,300], "
                    "power: [62,0,62,0], current: [120,0,118,0], voltage: [520,0,519,0], "
                    f"pdclass: [4,0,3,0], powerstatus: [{','.join(map(str, state.pstatus))}]"
                )
                self._send(200, html)
                return
            if self.path == "/MainRpm.htm":
                html = (
                    'firmwareStr: ["1.0.0 Build 2024"], workTime: ["3d 04:10:00"], '
                    "state: [1,1,1,1,1,1], spd_cfg: [1,1,1,1,1,1], "
                    "spd_act: [6,0,5,0,6,0], rx_rate: [12,0,4,0,48,0], "
                    "tx_rate: [8,0,2,0,15,0], is_poe_port: [1,1,1,1,0,0]"
                )
                self._send(200, html)
                return
            self._send(404, "not found")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = urllib.parse.parse_qs(raw)
            state.requests.append(("POST", self.path, form))
            if self.path == "/logon.cgi":
                ok = (
                    form.get("username") == ["root"]
                    and form.get("password") == [expected_pw]
                )
                state.logged_in = ok
                self._send(200, "ok" if ok else "err", cookie="JSESSIONID=abc" if ok else None)
                return
            if self.path == "/poe_port_config.cgi":
                assert form.get("token") == ["987654"]
                if "name_pstate" in form:
                    enable = form["name_pstate"] == ["2"]
                    for idx in range(1, 5):
                        if f"sel_{idx}" in form:
                            state.poe_state[idx - 1] = 1 if enable else 0
                            state.pstatus[idx - 1] = 2 if enable else 0
                for idx in range(1, 5):
                    if f"reset_{idx}" in form:
                        state.cycled.append(idx)
                        state.poe_state[idx - 1] = 1
                        state.pstatus[idx - 1] = 2
                self._send(200, "applied")
                return
            self._send(404, "unknown")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state


@pytest.fixture
def poe_env(monkeypatch, tmp_path):
    server, state = _start_fake_switch()
    _, port = server.server_address

    class _LocalSwitch(TPLinkSwitch):
        def __init__(self, host: str, timeout: float = 5.0) -> None:
            super().__init__(host="127.0.0.1", port=port, timeout=timeout)

    orig_run = poe_switch.run_switch_action

    def _fast_run(**kwargs):
        kwargs.setdefault("switch_cls", _LocalSwitch)
        kwargs["cooldown_s"] = 0.0
        kwargs["settle_s"] = 0.0
        return orig_run(**kwargs)

    monkeypatch.setattr(sc_board, "run_switch_action", _fast_run)

    cfg = AppConfig(
        staging_dir=str(tmp_path),
        poe_enabled=True,
        poe_host="192.168.1.100",
        poe_user="root",
        poe_password="123456",
        poe_ports=[
            {"port": 1, "serial": "COM3", "ip": "192.168.1.10"},
            {"port": 2, "serial": "COM4", "ip": "192.168.1.11"},
        ],
    )
    set_config(cfg)
    mcp = FastMCP("test-poe")
    sc_board.register(mcp)
    try:
        yield mcp, cfg, state
    finally:
        sc_board.shutdown()
        server.shutdown()
        server.server_close()


async def test_poe_control_status_and_linkrate(poe_env):
    mcp, _, state = poe_env
    tool = await mcp.get_tool("poe_control")

    res = await tool.run({"action": "status"})
    data = json.loads(res.content[0].text)
    assert data["global_power"] == {"limit_w": 65.0, "used_w": 12.4, "remain_w": 52.6}
    assert len(data["ports"]) == 6
    assert data["ports"][0]["serial"] == "COM3"
    assert data["ports"][0]["ip"] == "192.168.1.10"
    assert data["ports"][0]["role"] == "poe"
    assert data["ports"][0]["power_w"] == 6.2
    assert data["ports"][4]["role"] == "uplink"
    assert data["ports"][4]["poe_capable"] is False
    assert data["ports"][4]["rx_mbps"] == 48
    assert state.logouts == 1

    res_rate = await tool.run({"action": "linkrate"})
    rate = json.loads(res_rate.content[0].text)
    assert rate["total_rx_mbps"] == 64
    assert rate["total_tx_mbps"] == 25
    assert state.logouts == 2


async def test_poe_control_on_off_cycle_by_port_serial_and_ip(poe_env):
    mcp, _, state = poe_env
    tool = await mcp.get_tool("poe_control")

    # Turn on port 2 using mapped serial (even with serial:// prefix)
    res_on = await tool.run({"action": "on", "serial": "serial://COM4:115200"})
    data_on = json.loads(res_on.content[0].text)
    assert data_on["affected_ports"] == [2]
    assert state.poe_state[1] == 1

    # Turn off ports [1, 2] explicitly
    res_off = await tool.run({"action": "off", "ports": "1,2"})
    data_off = json.loads(res_off.content[0].text)
    assert data_off["affected_ports"] == [1, 2]
    assert state.poe_state[:2] == [0, 0]

    # Cycle port 1 via board IP mapping
    res_cycle = await tool.run({"action": "cycle", "ip": "192.168.1.10"})
    data_cycle = json.loads(res_cycle.content[0].text)
    assert data_cycle["affected_ports"] == [1]
    assert state.cycled == [1]
    assert state.poe_state[0] == 1


async def test_poe_control_validation_and_disabled_guard(poe_env):
    mcp, cfg, _ = poe_env
    tool = await mcp.get_tool("poe_control")

    # Reject uplink ports 5 & 6
    with pytest.raises(ToolError, match="uplink"):
        await tool.run({"action": "on", "ports": [5]})
    with pytest.raises(ToolError, match="uplink"):
        await tool.run({"action": "off", "ports": 6})

    # Unknown serial/ip
    with pytest.raises(ToolError, match="COM99"):
        await tool.run({"action": "cycle", "serial": "COM99"})

    # Disabled config blocks execution
    cfg.poe_enabled = False
    with pytest.raises(ToolError, match="disabled"):
        await tool.run({"action": "status"})

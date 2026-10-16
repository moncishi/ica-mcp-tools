"""Tests for serial connection — send, recv, connect/disconnect."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    SendExpectResult,
)
from mcp_tools.tools.remote_board.serial import SerialConnection


@pytest.fixture
def mock_serial() -> MagicMock:
    ser = MagicMock()
    ser.is_open = True
    ser.port = "/dev/ttyUSB0"
    ser.baudrate = 115200
    return ser


@pytest.fixture
def conn(mock_serial) -> SerialConnection:
    c = SerialConnection()
    c._ser = mock_serial
    c._config = ConnectionConfig(
        protocol="serial", host="/dev/ttyUSB0", timeout=30.0
    )
    return c


@pytest.mark.asyncio
async def test_send_writes_bytes(conn, mock_serial):
    """send() writes raw bytes to the serial port."""
    await conn.send(b"test data")
    mock_serial.write.assert_called_once_with(b"test data")


@pytest.mark.asyncio
async def test_send_not_connected():
    """send() raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.send(b"data")


@pytest.mark.asyncio
async def test_recv_collects_data(conn):
    """recv() returns what the reader thread has buffered, then clears it."""
    conn._rx_buffer.extend(b"hello")

    data = await conn.recv(timeout=0.5)
    assert data == b"hello"
    # take-and-clear: a second read finds an empty buffer
    assert await conn.recv(timeout=0.05) == b""


@pytest.mark.asyncio
async def test_recv_not_connected():
    """recv() raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.recv(timeout=1.0)


@pytest.mark.asyncio
async def test_serial_status_detects_free_port(monkeypatch):
    """serial_status reports an available port as not in_use."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-status-test")
    register_remote_board(app)

    class FakePort:
        device = "COM20"
        name = "COM20"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])

    class FakeSerial:
        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            pass

    monkeypatch.setattr("serial.Serial", FakeSerial)
    result = await app.call_tool("serial_status", {"port": "COM20"})
    payload = result.structured_content
    assert payload["port"] == "COM20"
    assert payload["exists"] is True
    assert payload["in_use"] is False
    assert payload["error"] == ""


@pytest.mark.asyncio
async def test_serial_status_detects_busy_port(monkeypatch):
    """serial_status surfaces a busy port without crashing."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-status-busy")
    register_remote_board(app)

    class FakePort:
        device = "COM21"
        name = "COM21"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])

    def _fail(*args, **kwargs):
        raise PermissionError("Access denied")

    monkeypatch.setattr("serial.Serial", _fail)
    result = await app.call_tool("serial_status", {"port": "COM21"})
    payload = result.structured_content
    assert payload["exists"] is True
    assert payload["in_use"] is True
    assert "Access denied" in payload["error"]


@pytest.mark.asyncio
async def test_connect_and_disconnect():
    """connect() opens port, disconnect() closes it."""
    ser = MagicMock()
    ser.is_open = True

    conn = SerialConnection()
    with patch("serial.Serial", return_value=ser):
        await conn.connect(
            ConnectionConfig(protocol="serial", host="COM3", baudrate=9600)
        )
        assert conn._ser is not None

    await conn.disconnect()
    assert conn._ser is None


@pytest.mark.asyncio
async def test_disconnect_not_connected():
    """disconnect is safe when not connected."""
    c = SerialConnection()
    await c.disconnect()


# ---------- forgiving connection_id resolution ----------

@pytest.fixture(autouse=True)
def _clean_registry():
    from mcp_tools.tools.remote_board.protocol import _connections

    _connections.clear()
    yield
    _connections.clear()


class _FakeConn:
    """Minimal ProtocolConnection stand-in for registry lookups."""

    connection_lost = False

    def __init__(self) -> None:
        self.disconnected = False

    async def disconnect(self) -> None:
        self.disconnected = True


def _text_of(result) -> str:
    """Pull the string payload out of a FastMCP tool result."""
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, str):
        return sc
    if isinstance(sc, dict):
        for key in ("result", "content"):
            if isinstance(sc.get(key), str):
                return sc[key]
    contents = getattr(result, "content", None) or []
    return getattr(contents[0], "text", "") if contents else ""


def test_find_connection_accepts_port_alias():
    from mcp_tools.tools.remote_board.protocol import find_connection, save_connection

    conn = _FakeConn()
    save_connection("serial://COM20:115200", conn)  # legacy id shape

    cid, found = find_connection("COM20", protocol="serial")
    assert cid == "serial://COM20:115200"
    assert found is conn
    # full id and bare id all resolve to the same session
    assert find_connection("serial://COM20:115200", protocol="serial")[1] is conn
    assert find_connection("COM20:115200", protocol="serial")[1] is conn


def test_find_connection_empty_needs_single_candidate():
    from mcp_tools.tools.remote_board.protocol import (
        ConnectionNotFound,
        find_connection,
        save_connection,
    )

    one = _FakeConn()
    save_connection("serial://COM20", one)
    assert find_connection("", protocol="serial")[1] is one

    save_connection("serial://COM21", _FakeConn())
    with pytest.raises(ConnectionNotFound) as exc:
        find_connection("", protocol="serial")
    assert exc.value.candidates == ["serial://COM20", "serial://COM21"]


def test_find_connection_drops_lost_connections():
    from mcp_tools.tools.remote_board.protocol import (
        ConnectionNotFound,
        _connections,
        find_connection,
        save_connection,
    )

    lost = _FakeConn()
    lost.connection_lost = True
    save_connection("serial://COM20", lost)

    with pytest.raises(ConnectionNotFound):
        find_connection("COM20", protocol="serial")
    assert "serial://COM20" not in _connections


def test_serial_conn_error_lists_candidates():
    from fastmcp.exceptions import ToolError

    from mcp_tools.tools.remote_board import _serial_conn
    from mcp_tools.tools.remote_board.protocol import save_connection

    save_connection("serial://COM20", _FakeConn())
    save_connection("serial://COM21", _FakeConn())

    with pytest.raises(ToolError, match="candidates"):
        _serial_conn("")

    with pytest.raises(ToolError, match="No active connection"):
        _serial_conn("COM99")


def _fake_serial_env(monkeypatch, tmp_path):
    """Patch serial.Serial + port enumeration for tool-level tests."""
    from mcp_tools.config import AppConfig

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.get_config",
        lambda: AppConfig(work_dir=str(tmp_path)),
    )

    class FakePort:
        device = "COM20"
        name = "COM20"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])

    opened: list = []

    class FakeSerial:
        def __init__(self, port, baudrate=0, **kwargs):
            self.port, self.baudrate = port, baudrate
            self.is_open = True
            self.in_waiting = 0
            opened.append(self)

        def set_buffer_size(self, **kwargs):
            pass

        def read(self, _n):
            return b""

        def write(self, _data):
            pass

        def close(self):
            self.is_open = False

    monkeypatch.setattr("serial.Serial", FakeSerial)
    return opened


@pytest.mark.asyncio
async def test_serial_connect_replaces_same_port_session(monkeypatch, tmp_path):
    """Reconnecting a port closes the old session first (was PermissionError)."""
    from fastmcp import FastMCP

    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-reconnect-test")
    register_remote_board(app)
    opened = _fake_serial_env(monkeypatch, tmp_path)

    first = await app.call_tool(
        "serial_connect", {"port": "COM20", "baudrate": 115200}
    )
    second = await app.call_tool(
        "serial_connect", {"port": "COM20", "baudrate": 921600}
    )

    assert "Connected: serial://COM20" in _text_of(first)
    assert "Connected: serial://COM20" in _text_of(second)
    assert "Warning" not in _text_of(second)  # nothing to warn about yet
    assert opened[0].is_open is False  # old session closed

    from mcp_tools.tools.remote_board.protocol import _connections

    assert list(_connections) == ["serial://COM20"]  # no leaked stale id


@pytest.mark.asyncio
async def test_serial_connect_warns_when_capture_dropped(monkeypatch, tmp_path):
    """Reconnecting without capture_file warns instead of silently stopping."""
    from fastmcp import FastMCP

    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-capture-warn-test")
    register_remote_board(app)
    _fake_serial_env(monkeypatch, tmp_path)

    await app.call_tool(
        "serial_connect", {"port": "COM20", "capture_file": "logs/flash.log"}
    )
    second = await app.call_tool("serial_connect", {"port": "COM20"})

    text = _text_of(second)
    assert "Warning: capture_file not set" in text
    assert "flash.log" in text  # the resolved old capture path


@pytest.mark.asyncio
async def test_serial_tools_accept_port_alias(monkeypatch, tmp_path):
    """Tools take COM20 or an omitted connection_id, not just the full id."""
    from fastmcp import FastMCP

    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-alias-test")
    register_remote_board(app)
    _fake_serial_env(monkeypatch, tmp_path)

    await app.call_tool("serial_connect", {"port": "COM20"})

    by_alias = await app.call_tool(
        "serial_read", {"connection_id": "COM20", "timeout_s": 0.05}
    )
    by_default = await app.call_tool("serial_read", {"timeout_s": 0.05})

    assert _text_of(by_alias) == "(no data)"
    assert _text_of(by_default) == "(no data)"

    gone = await app.call_tool("serial_disconnect", {})
    assert "Disconnected: serial://COM20" in _text_of(gone)


# ---------- baud change without reconnect ----------

def test_set_baud_updates_open_port(conn, mock_serial):
    """set_baud reconfigures the open port in place."""
    conn.set_baud(921600)
    assert mock_serial.baudrate == 921600
    assert conn._config.baudrate == 921600


def test_set_baud_keeps_capture_handle(conn, mock_serial, tmp_path):
    """The capture handle survives a baud change — zero timeline gap."""
    conn._capture_fh = open(tmp_path / "cap.log", "ab")  # noqa: SIM115
    try:
        handle = conn._capture_fh
        conn.set_baud(57600)
        assert conn._capture_fh is handle
    finally:
        conn._capture_fh.close()
        conn._capture_fh = None


@pytest.mark.asyncio
async def test_serial_set_baud_tool(monkeypatch, tmp_path):
    """serial_set_baud works without a disconnect/reconnect round trip."""
    from fastmcp import FastMCP

    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-set-baud-test")
    register_remote_board(app)
    _fake_serial_env(monkeypatch, tmp_path)

    await app.call_tool("serial_connect", {"port": "COM20", "baudrate": 115200})
    result = await app.call_tool("serial_set_baud", {"baudrate": 921600})
    assert "Baudrate set: 921600" in _text_of(result)

    with pytest.raises(Exception) as exc:
        await app.call_tool("serial_set_baud", {"baudrate": 0})
    assert "positive integer" in str(exc.value)

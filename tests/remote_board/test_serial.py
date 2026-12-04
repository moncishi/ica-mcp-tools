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
async def test_serial_status_never_opens_port(monkeypatch):
    """serial_status enumerates OS ports and _connections without opening serial.Serial."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register as register_remote_board
    from mcp_tools.tools.remote_board.protocol import save_connection

    app = FastMCP("serial-status-test")
    register_remote_board(app)

    class FakePort:
        device = "COM20"
        name = "COM20"
        description = "USB Serial"
        hwid = "USB VID:PID=1234:5678"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])
    monkeypatch.setattr(
        "serial.Serial",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not open port")),
    )

    free = (await app.call_tool("serial_status", {"port": "COM20"})).structured_content
    assert free["port"] == "COM20"
    assert free["exists"] is True
    assert free["in_use"] is False
    assert free["connected"] is False
    assert free["description"] == "USB Serial"
    assert free["error"] == ""

    missing = (await app.call_tool("serial_status", {"port": "COM99"})).structured_content
    assert missing["exists"] is False
    assert missing["connected"] is False

    fake_conn = _FakeConn()
    fake_conn._config = ConnectionConfig(protocol="serial", host="COM20", baudrate=921600)
    save_connection("serial://COM20", fake_conn)
    opened = (await app.call_tool("serial_status", {"port": "COM20"})).structured_content
    assert opened["exists"] is True
    assert opened["in_use"] is True
    assert opened["connected"] is True
    assert opened["connection_id"] == "serial://COM20"
    assert opened["baudrate"] == 921600


@pytest.mark.asyncio
async def test_host_status_discovers_ports_and_network(monkeypatch, tmp_path):
    """host_status bundles serial enumeration, active connections, and IPv4 probing."""
    from fastmcp import FastMCP
    from mcp_tools.config import AppConfig
    from mcp_tools.tools.remote_board import register as register_remote_board
    from mcp_tools.tools.remote_board.protocol import save_connection

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.get_config",
        lambda: AppConfig(staging_dir=str(tmp_path)),
    )

    class FakePort:
        device = "COM3"
        description = "CH340"
        hwid = "VID:1A86"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])
    monkeypatch.setattr(
        "serial.Serial",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not open port")),
    )
    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.get_network_info",
        lambda target_host="": {
            "interfaces": [{"name": "Ethernet", "ip": "192.168.1.10"}],
            "preferred_ip": "192.168.1.10" if target_host else None,
        },
    )

    app = FastMCP("host-status-test")
    register_remote_board(app)

    fake_conn = _FakeConn()
    fake_conn._config = ConnectionConfig(protocol="serial", host="COM3")
    save_connection("serial://COM3", fake_conn)

    res = (
        await app.call_tool("host_status", {"target_host": "192.168.1.1"})
    ).structured_content
    assert res["staging_dir"] == str(tmp_path)
    assert res["connections"] == ["serial://COM3"]
    assert res["serial_ports"][0]["connected"] is True
    assert res["serial_ports"][0]["connection_id"] == "serial://COM3"
    assert res["network"]["preferred_ip"] == "192.168.1.10"
    assert res["poe"] == {"enabled": False}


@pytest.mark.asyncio
async def test_host_status_includes_poe_mapping_when_enabled(monkeypatch, tmp_path):
    """When poe_enabled=True, host_status exposes safe PoE port <-> serial/ip map."""
    from fastmcp import FastMCP
    from mcp_tools.config import AppConfig
    from mcp_tools.tools.remote_board import register as register_remote_board

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.get_config",
        lambda: AppConfig(
            staging_dir=str(tmp_path),
            poe_enabled=True,
            poe_host="192.168.1.100",
            poe_password="secret",
            poe_ports=[{"port": 1, "serial": "COM3", "ip": "192.168.1.10"}],
        ),
    )

    class FakePort:
        device = "COM3"
        description = "CH340"
        hwid = "VID:1A86"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])
    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.get_network_info",
        lambda target_host="": {"interfaces": [], "preferred_ip": None},
    )

    app = FastMCP("host-status-poe")
    register_remote_board(app)

    res = (await app.call_tool("host_status", {})).structured_content
    assert res["serial_ports"][0]["poe_port"] == 1
    assert res["serial_ports"][0]["board_ip"] == "192.168.1.10"
    assert res["poe"] == {
        "enabled": True,
        "host": "192.168.1.100",
        "ports": [{"port": 1, "serial": "COM3", "ip": "192.168.1.10"}],
    }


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
        lambda: AppConfig(staging_dir=str(tmp_path)),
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


@pytest.mark.asyncio
async def test_serial_connect_sets_dtr_rts_before_open(monkeypatch):
    """When dtr or rts is given, pins are set on Serial() before calling open()."""
    events: list[str] = []

    class PreOpenSerial:
        def __init__(self, *args, **kwargs):
            assert not args and not kwargs
            self.is_open = False
            self.in_waiting = 0
            self.port = None
            self.baudrate = None
            self._dtr = None
            self._rts = None

        @property
        def dtr(self):
            return self._dtr

        @dtr.setter
        def dtr(self, val):
            events.append(f"dtr={val}")
            self._dtr = val

        @property
        def rts(self):
            return self._rts

        @rts.setter
        def rts(self, val):
            events.append(f"rts={val}")
            self._rts = val

        def open(self):
            events.append("open")
            self.is_open = True

        def set_buffer_size(self, **kwargs):
            pass

        def close(self):
            self.is_open = False

    monkeypatch.setattr("serial.Serial", PreOpenSerial)
    conn = SerialConnection()
    await conn.connect(
        ConnectionConfig(
            protocol="serial",
            host="COM5",
            baudrate=115200,
            extra={"dtr": False, "rts": False},
        )
    )
    try:
        assert events == ["dtr=False", "rts=False", "open"]
    finally:
        await conn.disconnect()


@pytest.mark.asyncio
async def test_serial_execute_tool(monkeypatch, tmp_path):
    """serial_execute sends command with configured line_ending and strips prompt."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-exec-test")
    register_remote_board(app)
    opened = _fake_serial_env(monkeypatch, tmp_path)

    await app.call_tool("serial_connect", {"port": "COM20", "line_ending": "\\r"})

    from mcp_tools.tools.remote_board.protocol import get_connection

    ser_conn = get_connection("serial://COM20")
    opened[0].write = lambda data: ser_conn._rx_buffer.extend(
        data + b"hi\r\nroot@dut:~# "
    )

    res = (await app.call_tool("serial_execute", {"command": "echo hi"})).structured_content
    assert res["output"] == "hi"
    assert res["timed_out"] is False


@pytest.mark.asyncio
async def test_serial_reconnect_grace_tolerates_brief_drop(monkeypatch):
    """Transient disconnect within reconnect_grace_s reopens port without marking lost."""
    import serial

    class FakePort:
        device = "COM7"

    present = [True]
    monkeypatch.setattr(
        "serial.tools.list_ports.comports",
        lambda: [FakePort()] if present[0] else [],
    )

    instances: list[MagicMock] = []

    def _make_ser(*args, **kwargs):
        ser = MagicMock()
        ser.is_open = True
        ser.port = "COM7"
        ser.baudrate = 115200
        ser.in_waiting = 0
        instances.append(ser)
        if len(instances) == 1:
            # Fail once in reader loop when present toggles False
            ser._fail = False

            def _in_waiting():
                if ser._fail:
                    raise serial.SerialException("USB unplugged")
                return 0

            type(ser).in_waiting = property(lambda s: _in_waiting())
        return ser

    monkeypatch.setattr("serial.Serial", _make_ser)

    conn = SerialConnection()
    await conn.connect(
        ConnectionConfig(
            protocol="serial",
            host="COM7",
            extra={"reconnect_grace_s": 1.0},
        )
    )
    try:
        present[0] = False
        instances[0]._fail = True
        await asyncio.sleep(0.25)
        assert conn.reconnecting is True
        with pytest.raises(RuntimeError, match="reconnecting"):
            conn.send_text("ls\n")

        present[0] = True
        await asyncio.sleep(0.35)
        assert conn.reconnecting is False
        assert conn.connection_lost is False
        assert len(instances) >= 2
    finally:
        await conn.disconnect()


@pytest.mark.asyncio
async def test_serial_read_fast_fails_when_port_locked(monkeypatch, tmp_path):
    """serial_read bounds lock wait inside timeout_s and reports busy clearly."""
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from mcp_tools.tools.remote_board import register as register_remote_board
    from mcp_tools.tools.remote_board.protocol import get_connection

    app = FastMCP("serial-busy-test")
    register_remote_board(app)
    opened = _fake_serial_env(monkeypatch, tmp_path)

    await app.call_tool("serial_connect", {"port": "COM20"})
    conn = get_connection("serial://COM20")

    await conn._lock.acquire()
    try:
        with pytest.raises(ToolError, match="busy"):
            await app.call_tool("serial_read", {"timeout_s": 0.1})
    finally:
        conn._lock.release()

    res = await app.call_tool("serial_send", {"data": "hi\r", "timeout_s": 2.5})
    assert "Sent 3 bytes" in _text_of(res)
    assert opened[0].write_timeout is None


@pytest.mark.asyncio
async def test_serial_expect_send_cancel_stops_worker_before_unlock(monkeypatch, tmp_path):
    """Cancelling an in-flight serial_expect_send stops the worker thread cleanly."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register as register_remote_board
    from mcp_tools.tools.remote_board.protocol import get_connection

    app = FastMCP("serial-cancel-test")
    register_remote_board(app)
    _fake_serial_env(monkeypatch, tmp_path)

    await app.call_tool("serial_connect", {"port": "COM20"})
    conn = get_connection("serial://COM20")

    task = asyncio.create_task(
        app.call_tool(
            "serial_expect_send",
            {"pre_pattern": "NEVER", "timeout_s": 5.0},
        )
    )
    await asyncio.sleep(0.05)
    assert conn._lock.locked()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert conn._op_cancel.is_set()
    assert not conn._lock.locked()
    conn._rx_buffer.extend(b"after-cancel\n")
    out = await app.call_tool("serial_read", {"timeout_s": 0.2})
    assert "after-cancel" in _text_of(out)

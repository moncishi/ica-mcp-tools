"""Regression tests for sc_board ReverseTunnel stop races (R8)."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

EXTENSIONS_DIR = Path(__file__).resolve().parents[1] / "extensions"
if str(EXTENSIONS_DIR) not in sys.path:
    sys.path.insert(0, str(EXTENSIONS_DIR))

from sc_board.tunnel import ReverseTunnel


def _make_cfg(**overrides):
    """Fake cfg — AppConfig rejects reconnect_interval_s < 1."""
    cfg = {
        "server_host": "10.0.0.1",
        "server_user": "builder",
        "reconnect_interval_s": 0.05,
        "tunnel_forwards": [
            {"local_port": 19400, "target_host": "192.168.1.1", "target_port": 22},
        ],
    }
    cfg.update(overrides)
    return type("FakeCfg", (), cfg)()


def _make_transport(is_active: bool = True) -> MagicMock:
    transport = MagicMock()
    transport.is_active.return_value = is_active
    return transport


def test_no_reconnect_after_stop():
    """After stop() the watchdog must never call transport.connect again."""
    tunnel = ReverseTunnel(_make_cfg())
    transport = _make_transport(is_active=False)
    with patch("sc_board.tunnel.paramiko.Transport", return_value=transport):
        tunnel.start("secret")
    tunnel.stop()

    calls_after_stop = transport.connect.call_count
    time.sleep(0.15)  # > 2 * reconnect_interval_s
    assert transport.connect.call_count == calls_after_stop


def test_stop_clears_password():
    tunnel = ReverseTunnel(_make_cfg())
    with patch("sc_board.tunnel.paramiko.Transport", return_value=_make_transport()):
        tunnel.start("hunter2")
    assert tunnel._password == "hunter2"

    tunnel.stop()
    assert tunnel._password == ""


def test_connect_transport_closes_local_transport_on_failure():
    """A failed connect must close the local transport and re-raise."""
    transport = _make_transport()
    transport.connect.side_effect = RuntimeError("connect failed")
    tunnel = ReverseTunnel(_make_cfg())

    with (
        patch("sc_board.tunnel.paramiko.Transport", return_value=transport),
        pytest.raises(RuntimeError),
    ):
        tunnel._connect_transport()

    transport.close.assert_called_once()
    assert tunnel._transport is None


def test_start_propagates_connect_failure():
    """start() propagates the connect error (tunnel_control turns it into
    ToolError) while still closing the local transport."""
    transport = _make_transport()
    transport.connect.side_effect = RuntimeError("connect failed")
    tunnel = ReverseTunnel(_make_cfg())

    with (
        patch("sc_board.tunnel.paramiko.Transport", return_value=transport),
        pytest.raises(RuntimeError),
    ):
        tunnel.start("secret")

    transport.close.assert_called_once()


def test_stop_is_idempotent():
    tunnel = ReverseTunnel(_make_cfg())
    with patch("sc_board.tunnel.paramiko.Transport", return_value=_make_transport()):
        tunnel.start("secret")

    tunnel.stop()
    tunnel.stop()  # must not raise
    assert tunnel._password == ""


def test_watchdog_checks_stop_after_acquiring_lock():
    """The watchdog must re-check the stop event once it holds the lock —
    otherwise it reconnects after stop() was called."""
    tunnel = ReverseTunnel(_make_cfg())
    transport = _make_transport(is_active=False)
    tunnel._transport = transport

    tunnel._lock.acquire()
    with patch("sc_board.tunnel.paramiko.Transport", return_value=transport):
        thread = threading.Thread(target=tunnel._watchdog_loop, daemon=True)
        thread.start()
        time.sleep(0.1)  # watchdog's wait(0.05) elapses; it now waits on the lock
        tunnel._stop_event.set()
        tunnel._lock.release()
        thread.join(2)

    assert not thread.is_alive()
    transport.connect.assert_not_called()


def test_connect_uses_configured_server_port():
    transport = _make_transport()
    tunnel = ReverseTunnel(_make_cfg(server_port=2222))

    with patch(
        "sc_board.tunnel.paramiko.Transport", return_value=transport
    ) as transport_cls:
        tunnel.start("secret")
    tunnel.stop()

    transport_cls.assert_called_once_with(("10.0.0.1", 2222))


def test_connect_supports_server_key_path(tmp_path):
    key_file = tmp_path / "id_ed25519"
    key_file.write_text("dummy-key")
    transport = _make_transport()
    fake_pkey = MagicMock()
    tunnel = ReverseTunnel(_make_cfg(server_key_path=str(key_file)))

    with (
        patch("sc_board.tunnel.paramiko.Transport", return_value=transport),
        patch.object(
            tunnel, "_load_private_key", return_value=fake_pkey
        ) as load_key,
    ):
        tunnel.start("")
    tunnel.stop()

    load_key.assert_called_once()
    transport.connect.assert_called_once_with(username="builder", pkey=fake_pkey)
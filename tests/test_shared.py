"""Tests for shared utilities: logger, protocol helpers."""

from __future__ import annotations

import logging

import pytest

from mcp_tools.shared.logger import configure, get_logger
from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    TransferResult,
    SendExpectResult,
    disconnect_all_connections,
    get_connection,
    save_connection,
)


class TestLogger:
    def test_get_logger_creates_handler(self):
        logger = get_logger("test_logger")
        assert logger.name == "test_logger"
        assert logger.level == logging.INFO

    def test_configure_sets_level(self):
        configure(logging.DEBUG)
        root = logging.getLogger()
        assert root.isEnabledFor(logging.DEBUG)
        # Reset for other tests
        configure(logging.WARNING)

    def test_configure_adds_handler_when_missing(self):
        root = logging.getLogger()
        root.handlers.clear()
        configure(logging.INFO)
        assert len(root.handlers) > 0


class TestProtocolTypes:
    def test_connection_config_defaults(self):
        cfg = ConnectionConfig(protocol="ssh")
        assert cfg.protocol == "ssh"
        assert cfg.port == 22
        assert cfg.timeout == 30.0
        assert cfg.private_key == ""

    def test_connection_config_serial_defaults(self):
        cfg = ConnectionConfig(protocol="serial")
        assert cfg.protocol == "serial"
        assert cfg.baudrate == 115200
        assert cfg.prompt_pattern == r".*[#$>]\s*$"

    def test_execute_result_defaults(self):
        r = ExecuteResult(output="hello")
        assert r.output == "hello"
        assert r.exit_code is None
        assert r.timed_out is False

    def test_execute_result_timeout(self):
        r = ExecuteResult(output="partial", timed_out=True)
        assert r.timed_out

    def test_transfer_result(self):
        r = TransferResult(bytes_transferred=100, duration_ms=50.0)
        assert r.bytes_transferred == 100
        assert r.duration_ms == 50.0

    def test_send_expect_result_matched(self):
        r = SendExpectResult(data="output", matched=True, timed_out=False, match_position=6)
        assert r.matched
        assert r.match_position == 6

    def test_send_expect_result_timeout(self):
        r = SendExpectResult(data="partial", matched=False, timed_out=True)
        assert r.timed_out
        assert not r.matched


class TestConnectionRegistry:
    def test_save_and_get(self):
        from unittest.mock import MagicMock
        conn = MagicMock()
        save_connection("test-id", conn)
        assert get_connection("test-id") is conn

    def test_get_nonexistent(self):
        assert get_connection("nonexistent") is None

    def test_disconnect_all(self):
        from unittest.mock import MagicMock
        conn1 = MagicMock()
        conn2 = MagicMock()
        save_connection("c1", conn1)
        save_connection("c2", conn2)

        import asyncio
        asyncio.run(disconnect_all_connections())

        conn1.disconnect.assert_called_once()
        conn2.disconnect.assert_called_once()
        assert get_connection("c1") is None
        assert get_connection("c2") is None

    def test_disconnect_all_handles_errors(self):
        from unittest.mock import MagicMock
        conn = MagicMock()
        conn.disconnect.side_effect = RuntimeError("fail")
        save_connection("bad", conn)

        import asyncio
        # Should not raise
        asyncio.run(disconnect_all_connections())

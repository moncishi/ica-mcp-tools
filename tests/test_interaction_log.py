"""Tests for unified per-instance, per-connection interaction & audit logs (P2)."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from mcp_tools.shared.interaction_log import (
    init_interaction_logs,
    normalize_connection_id,
    redact_sensitive,
)


def test_normalize_and_redact():
    assert normalize_connection_id("serial://COM3") == "serial_COM3"
    assert normalize_connection_id("ssh://192.168.1.1:22") == "ssh_192.168.1.1_22"

    redacted = redact_sensitive(
        {
            "host": "192.168.1.1",
            "password": "secret",
            "private_key": "/home/u/.ssh/id_rsa",
            "token": "",
            "nested": {"relay_token": "abc", "source_password": "xyz", "port": 22},
        }
    )
    assert redacted == {
        "host": "192.168.1.1",
        "password": "***",
        "private_key": "***",
        "token": "",
        "nested": {"relay_token": "***", "source_password": "***", "port": 22},
    }


def test_same_instance_same_connection_appends_single_file(tmp_path):
    mgr = init_interaction_logs(tmp_path, instance_id="20261126_153500_99")

    mgr.log_event("serial", "serial://COM3", "event", "connected baud=115200")
    mgr.log_event("serial", "serial://COM3", "tx", "'version\\r'")
    mgr.log_rx_chunk("serial", "serial://COM3", b"U-Boot 2024\r\n")
    mgr.log_event("serial", "serial://COM3", "event", "baud=921600")
    mgr.log_event("serial", "serial://COM3", "event", "reconnected")

    # Separate SSH session + future protocol support
    mgr.log_event("ssh", "ssh://192.168.1.1:22", "cmd", "uname -a")
    mgr.log_event("ssh", "ssh://192.168.1.1:22", "shell_tx", "cd /tmp")
    mgr.log_event("telnet", "telnet://10.0.0.5:23", "tx", "help")

    serial_log = tmp_path / "logs" / "20261126_153500_99_serial_COM3.log"
    ssh_log = tmp_path / "logs" / "20261126_153500_99_ssh_192.168.1.1_22.log"
    telnet_log = tmp_path / "logs" / "20261126_153500_99_telnet_10.0.0.5_23.log"

    text = serial_log.read_text(encoding="utf-8")
    assert "[SERIAL EVENT] connected baud=115200" in text
    assert "[SERIAL TX]" in text
    assert "[SERIAL RX] U-Boot 2024" in text
    assert "[SERIAL EVENT] baud=921600" in text
    assert "[SERIAL EVENT] reconnected" in text

    ssh_text = ssh_log.read_text(encoding="utf-8")
    assert "[SSH CMD] uname -a" in ssh_text
    assert "[SSH SHELL_TX] cd /tmp" in ssh_text
    assert telnet_log.exists()


def test_audit_log_records_client_and_masks_secrets(tmp_path):
    mgr = init_interaction_logs(tmp_path, instance_id="20261126_153500_77")
    mgr.record_audit(
        "devin-agent",
        "ssh_connect",
        {"host": "10.0.0.1", "password": "pw", "private_key": "/k"},
        connection_id="ssh://10.0.0.1:22",
    )

    audit_path = mgr.audit_log_path()
    assert audit_path is not None
    content = audit_path.read_text(encoding="utf-8")
    assert "client=devin-agent" in content
    assert "tool=ssh_connect" in content
    assert '"password":"***"' in content
    assert '"private_key":"***"' in content
    assert "pw" not in content
    assert "/k" not in content
    assert mgr.last_client_id == "devin-agent"


def test_log_rotation_limits_single_file_size(tmp_path):
    mgr = init_interaction_logs(
        tmp_path,
        instance_id="20261126_153500_88",
        max_bytes=120,
        backup_count=2,
    )
    for i in range(10):
        mgr.log_event("serial", "serial://COM4", "rx", f"line-{i}-" + ("A" * 40))

    primary = mgr.connection_log_path("serial://COM4")
    assert primary is not None and primary.exists()
    assert primary.stat().st_size <= 200
    assert (tmp_path / "logs" / f"{primary.name}.1").exists()


def test_serial_capture_file_stays_raw_bytes_while_interaction_log_formatted(tmp_path):
    from mcp_tools.tools.remote_board.protocol import ConnectionConfig
    from mcp_tools.tools.remote_board.serial import SerialConnection

    mgr = init_interaction_logs(tmp_path, instance_id="20261126_153500_55")
    cap = tmp_path / "raw_cap.bin"

    c = SerialConnection()
    c._config = ConnectionConfig(protocol="serial", host="COM9", capture_file=str(cap))
    c._capture_fh = open(cap, "wb")  # noqa: SIM115
    c._ser = MagicMock()
    c._ser.is_open = True
    try:
        # Simulate incoming raw bytes + outgoing command
        c._capture_fh.write(b"\r\nRAW\x01BYTES\r\n")
        c._capture_fh.flush()
        mgr.log_rx_chunk("serial", "serial://COM9", b"Booting\r\n")
        asyncio.run(c.send(b"ls\r"))
    finally:
        c._capture_fh.close()
        c._capture_fh = None

    assert cap.read_bytes() == b"\r\nRAW\x01BYTES\r\n"
    log_text = mgr.connection_log_path("serial://COM9").read_text(encoding="utf-8")
    assert "[SERIAL RX] Booting" in log_text
    assert "[SERIAL TX]" in log_text

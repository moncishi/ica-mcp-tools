"""Tests for config loading."""

from __future__ import annotations

import json
import os

import pytest

from mcp_tools.config import AppConfig, load_config


class TestAppConfig:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.port == 3456
        assert cfg.plugin_scan_path == "./extensions/"

    def test_custom_port(self):
        cfg = AppConfig(port=8080)
        assert cfg.port == 8080

    def test_invalid_port(self):
        with pytest.raises(ValueError, match="Invalid port"):
            AppConfig(port=99999)

    def test_negative_port(self):
        with pytest.raises(ValueError, match="Invalid port"):
            AppConfig(port=-1)


class TestLoadConfig:
    def test_load_from_file(self, tmp_path):
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        config_file = config_dir / "mcp-server.config.json"
        config_file.write_text(json.dumps({
            "port": 8888,
            "plugin_scan_path": "/data/plugins/",
        }))

        cfg = load_config(str(config_file))
        assert cfg.port == 8888
        assert cfg.plugin_scan_path == "/data/plugins/"

    def test_load_file_not_found_returns_defaults(self):
        cfg = load_config("/nonexistent/path/config.json")
        assert cfg.port == 3456
        assert isinstance(cfg, AppConfig)

    def test_load_empty_config(self, tmp_path):
        """Partial JSON merges with defaults."""
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        config_file = config_dir / "mcp-server.config.json"
        config_file.write_text("{}")

        cfg = load_config(str(config_file))
        assert cfg.port == 3456
        assert cfg.plugin_scan_path == "./extensions/"

    def test_load_utf8_chinese_values(self, tmp_path):
        """Non-ASCII config values load (file is read as UTF-8)."""
        config_file = tmp_path / "cfg.json"
        config_file.write_text(
            json.dumps(
                {"tftpd32_dir": r"D:\004.software\tftpd客户服务端"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        cfg = load_config(str(config_file))
        assert "tftpd" in cfg.tftpd32_dir

    def test_unknown_keys_ignored(self, tmp_path):
        config_file = tmp_path / "cfg.json"
        config_file.write_text(json.dumps({"port": 9000, "nope": 1}))

        cfg = load_config(str(config_file))
        assert cfg.port == 9000

    def test_frozen_uses_meipass_config(self, tmp_path, monkeypatch):
        """Frozen (PyInstaller) builds read the bundled _internal/config."""
        import sys

        meipass = tmp_path / "_internal"
        (meipass / "config").mkdir(parents=True)
        (meipass / "config" / "mcp-server.config.json").write_text(
            json.dumps({"port": 7777}), encoding="utf-8"
        )
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
        monkeypatch.chdir(tmp_path)  # cwd fallback must not interfere

        cfg = load_config()
        assert cfg.port == 7777


class TestNewFields:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.token == ""
        assert cfg.staging_dir == r"D:\ica-mcp"
        assert "tftpd" in cfg.tftpd32_dir
        assert cfg.tftp_backend == "builtin"
        assert cfg.tftp_port == 69
        assert cfg.poe_enabled is False
        assert cfg.poe_host == ""
        assert cfg.poe_user == "root"
        assert cfg.poe_password == ""
        assert cfg.poe_ports == []
        assert cfg.server_host == ""

    def test_poe_ports_validation(self):
        cfg = AppConfig(
            poe_enabled=True,
            poe_host="192.168.1.100",
            poe_ports=[
                {"port": 1, "serial": "COM3", "ip": "192.168.1.10"},
                {"port": 4, "serial": "COM6", "ip": "192.168.1.13"},
            ],
        )
        assert len(cfg.poe_ports) == 2
        with pytest.raises(ValueError, match="poe_ports"):
            AppConfig(poe_ports=[{"port": 5, "serial": "COM3", "ip": "192.168.1.10"}])
        with pytest.raises(ValueError, match="Duplicate port"):
            AppConfig(
                poe_ports=[
                    {"port": 1, "serial": "COM3", "ip": "192.168.1.10"},
                    {"port": 1, "serial": "COM4", "ip": "192.168.1.11"},
                ]
            )
        assert cfg.server_port == 22
        assert cfg.server_user == ""
        assert cfg.server_key_path == ""
        assert cfg.serial_rx_max_mb == 1
        assert cfg.serial_default_baud == 115200

    def test_tftp_backend_and_port_validation(self):
        cfg = AppConfig(tftp_backend="builtin", tftp_port=10069)
        assert cfg.tftp_backend == "builtin"
        assert cfg.tftp_port == 10069
        assert AppConfig(tftp_port=0).tftp_port == 0
        with pytest.raises(ValueError, match="tftp_backend"):
            AppConfig(tftp_backend="invalid")
        with pytest.raises(ValueError, match="tftp_port"):
            AppConfig(tftp_port=-1)
        with pytest.raises(ValueError, match="tftp_port"):
            AppConfig(tftp_port=70000)

    def test_invalid_server_port(self):
        with pytest.raises(ValueError, match="server_port"):
            AppConfig(server_port=0)
        with pytest.raises(ValueError, match="server_port"):
            AppConfig(server_port=70000)

    def test_invalid_rx_max(self):
        with pytest.raises(ValueError, match="serial_rx_max_mb"):
            AppConfig(serial_rx_max_mb=0)

    def test_relay_name_strict_x_testpc_rules(self):
        assert AppConfig(relay_name="pc-01_A").relay_name == "pc-01_A"
        assert AppConfig(relay_name="a" * 64).relay_name == "a" * 64
        with pytest.raises(ValueError, match="relay_name"):
            AppConfig(relay_name="bad/name")
        with pytest.raises(ValueError, match="relay_name"):
            AppConfig(relay_name="a" * 65)


class TestResolveInWorkDir:
    def test_relative_name_resolves_under_staging_dir(self, tmp_path):
        cfg = AppConfig(staging_dir=str(tmp_path))

        got = cfg.resolve_in_staging_dir("logs/flash.log")

        expected = (tmp_path / "logs" / "flash.log").resolve()
        assert str(got).lower() == str(expected).lower()

    def test_absolute_inside_allowed(self, tmp_path):
        cfg = AppConfig(staging_dir=str(tmp_path))
        inside = tmp_path / "fw.bin"

        got = cfg.resolve_in_staging_dir(str(inside))

        assert str(got).lower() == str(inside.resolve()).lower()

    def test_parent_traversal_rejected(self, tmp_path):
        cfg = AppConfig(staging_dir=str(tmp_path))

        with pytest.raises(ValueError, match="escapes staging_dir"):
            cfg.resolve_in_staging_dir("../evil.bin")

    def test_absolute_outside_rejected(self, tmp_path):
        cfg = AppConfig(staging_dir=str(tmp_path))
        outside = tmp_path.parent / "elsewhere" / "evil.bin"

        with pytest.raises(ValueError, match="escapes staging_dir"):
            cfg.resolve_in_staging_dir(str(outside))

    @pytest.mark.skipif(os.name != "nt", reason="drive letters are Windows-only")
    def test_foreign_drive_rejected(self, tmp_path):
        cfg = AppConfig(staging_dir=str(tmp_path))

        with pytest.raises(ValueError, match="escapes staging_dir"):
            cfg.resolve_in_staging_dir(r"Z:\other\evil.bin")

    @pytest.mark.skipif(os.name != "nt", reason="case-insensitive FS only")
    def test_case_insensitive_comparison(self, tmp_path):
        cfg = AppConfig(staging_dir=str(tmp_path))
        upper = str(tmp_path).upper() + r"\LOGS\a.log"

        got = cfg.resolve_in_staging_dir(upper)

        assert str(got).lower().startswith(str(tmp_path.resolve()).lower())


def test_format_server_name_and_unified_aliases(tmp_path):
    from mcp_tools.config import AppConfig, format_server_name, load_config

    assert format_server_name("a003721") == "Ica-mcp-a003721"
    assert format_server_name("") == "Ica-mcp-default"
    assert AppConfig(relay_name="a003721").mcp_server_name == "Ica-mcp-a003721"
    assert AppConfig().device_id == "default"

    cfg_file = tmp_path / "alias.json"
    cfg_file.write_text(
        '{"worker_ws_url": "wss://dc.monci.top/device/connect", "device_token": "tok", "device_id": "lab-1"}',
        encoding="utf-8",
    )
    loaded = load_config(cfg_file)
    assert loaded.relay_worker_url == "wss://dc.monci.top/device/connect"
    assert loaded.relay_token == "tok"
    assert loaded.relay_name == "lab-1"
    assert loaded.mcp_server_name == "Ica-mcp-lab-1"


def test_load_config_legacy_work_dir_fallback(tmp_path):
    import json
    from mcp_tools.config import load_config

    legacy_file = tmp_path / "legacy.json"
    legacy_file.write_text(json.dumps({"work_dir": r"D:\old-exchange"}), encoding="utf-8")
    loaded = load_config(legacy_file)
    assert loaded.staging_dir == r"D:\old-exchange"

    both_file = tmp_path / "both.json"
    both_file.write_text(
        json.dumps({"work_dir": r"D:\old-exchange", "staging_dir": r"D:\new-staging"}),
        encoding="utf-8",
    )
    loaded_both = load_config(both_file)
    assert loaded_both.staging_dir == r"D:\new-staging"

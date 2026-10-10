"""Tests for config loading."""

from __future__ import annotations

import json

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

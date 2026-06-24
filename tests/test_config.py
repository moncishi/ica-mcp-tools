"""Tests for config loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_tools.config import AppConfig, EmbeddingConfig, load_config


class TestEmbeddingConfig:
    def test_defaults(self):
        cfg = EmbeddingConfig()
        assert cfg.provider == "dashscope"
        assert cfg.model == "text-embedding-v2"
        assert cfg.api_key is None

    def test_custom_values(self):
        cfg = EmbeddingConfig(provider="openai", model="text-embedding-3-small", api_key="sk-...")
        assert cfg.provider == "openai"
        assert cfg.api_key == "sk-..."


class TestAppConfig:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.port == 3456
        assert cfg.knowledge_base_dir == "./kb"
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
            "knowledge_base_dir": "/data/kb",
            "plugin_scan_path": "/data/plugins/",
            "embedding": {
                "provider": "deepseek",
                "model": "custom-model",
            },
        }))

        cfg = load_config(str(config_file))
        assert cfg.port == 8888
        assert cfg.knowledge_base_dir == "/data/kb"
        assert cfg.plugin_scan_path == "/data/plugins/"
        assert cfg.embedding.provider == "deepseek"
        assert cfg.embedding.model == "custom-model"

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
        assert cfg.embedding.provider == "dashscope"

    def test_load_partial_embedding(self, tmp_path):
        """Partial embedding config only overrides specified fields."""
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        config_file = config_dir / "mcp-server.config.json"
        config_file.write_text(json.dumps({
            "embedding": {"provider": "openai"},
        }))

        cfg = load_config(str(config_file))
        assert cfg.embedding.provider == "openai"
        assert cfg.embedding.model == "text-embedding-v2"  # default
        assert cfg.embedding.cache_dir is None
        assert cfg.embedding.local_files_only is False

    def test_load_embedding_cache_configuration(self, tmp_path):
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        config_file = config_dir / "mcp-server.config.json"
        config_file.write_text(json.dumps({
            "embedding": {
                "model": "all-MiniLM-L6-v2",
                "cache_dir": "/tmp/hf-cache",
                "local_files_only": True,
            }
        }))

        cfg = load_config(str(config_file))
        assert cfg.embedding.model == "all-MiniLM-L6-v2"
        assert cfg.embedding.cache_dir == "/tmp/hf-cache"
        assert cfg.embedding.local_files_only is True

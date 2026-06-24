"""Application configuration — dataclass + JSON file loading."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal


@dataclass
class EmbeddingConfig:
    provider: Literal["local", "openai", "deepseek", "dashscope"] = "dashscope"
    model: str = "text-embedding-v2"
    api_key: str | None = None
    cache_dir: str | None = None
    local_files_only: bool = False


@dataclass
class AppConfig:
    port: int = 3456
    knowledge_base_dir: str = "./kb"
    plugin_scan_path: str = "./extensions/"
    vectorstore_dir: str = "~/.local/share/rag-mcp"
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    auto_ingest_dirs: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.port < 1 or self.port > 65535:
            raise ValueError(f"Invalid port: {self.port}")


def load_config(path: str | None = None) -> AppConfig:
    """Load config from a JSON file, falling back to defaults."""
    if path is None:
        # Look for config relative to package, repo root, or cwd.
        repo_root = Path(__file__).resolve().parents[2]
        candidates = [
            repo_root / "config" / "mcp-server.config.json",
            Path("config/mcp-server.config.json"),
            Path.cwd() / "config" / "mcp-server.config.json",
        ]
    else:
        candidates = [Path(path)]

    for candidate in candidates:
        if candidate.exists():
            with open(candidate) as fh:
                data = json.load(fh)
            cfg = AppConfig(
                port=data.get("port", 3456),
                knowledge_base_dir=data.get("knowledge_base_dir", "./kb"),
                plugin_scan_path=data.get("plugin_scan_path", "./extensions/"),
                vectorstore_dir=data.get("vectorstore_dir", "~/.local/share/rag-mcp"),
                auto_ingest_dirs=data.get("auto_ingest_dirs", []),
            )
            emb = data.get("embedding", {})
            if emb:
                cfg.embedding = EmbeddingConfig(
                    provider=emb.get("provider", "dashscope"),
                    model=emb.get("model", "text-embedding-v2"),
                    api_key=emb.get("api_key"),
                    cache_dir=emb.get("cache_dir"),
                    local_files_only=emb.get("local_files_only", False),
                )
            return cfg

    return AppConfig()

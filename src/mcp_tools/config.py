"""Application configuration — dataclass + JSON file loading."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class AppConfig:
    port: int = 3456
    plugin_scan_path: str = "./extensions/"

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
            return AppConfig(
                port=data.get("port", 3456),
                plugin_scan_path=data.get("plugin_scan_path", "./extensions/"),
            )

    return AppConfig()

"""Web management server entry point.

Usage:
    python -m mcp_tools.web_main
    python -m mcp_tools.web_main --port 8080
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "web.config.json"


def _load_config() -> dict:
    """Load web config from file, with defaults."""
    defaults = {
        "web_port": 8080,
        "mcp_server_url": "http://localhost:3456",
        "chroma_dir": "~/.local/share/rag-mcp",
        "static_dir": str(Path(__file__).resolve().parent.parent.parent / "web" / "dist"),
    }

    config_path = _DEFAULT_CONFIG_PATH
    if config_path.exists():
        try:
            with open(config_path, encoding="utf-8") as f:
                user_config = json.load(f)
            defaults.update(user_config)
            logger.info("Loaded web config from %s", config_path)
        except Exception as exc:
            logger.warning("Failed to load config from %s: %s", config_path, exc)

    return defaults


def main() -> None:
    """CLI entry point."""
    from mcp_tools.shared.logger import configure
    configure()

    parser = argparse.ArgumentParser(description="Web management server for ica-mcp-tool")
    parser.add_argument("--port", type=int, default=None, help="Server port")
    parser.add_argument("--mcp-url", default=None, help="MCP server URL")
    parser.add_argument("--chroma-dir", default=None, help="ChromaDB data directory")
    args = parser.parse_args()

    config = _load_config()
    port = args.port or config["web_port"]
    mcp_url = args.mcp_url or config["mcp_server_url"]
    chroma_dir = args.chroma_dir or config["chroma_dir"]
    static_dir = config["static_dir"]

    from mcp_tools.web.app import create_app
    app = create_app(
        mcp_server_url=mcp_url,
        chroma_dir=chroma_dir,
        static_dir=static_dir,
    )

    logger.info("Web server starting on 0.0.0.0:%d", port)
    app.run(host="0.0.0.0", port=port, debug=False)


if __name__ == "__main__":
    main()

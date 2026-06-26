"""Flask application factory for the web management UI."""

from __future__ import annotations

import logging
from pathlib import Path

from flask import Flask, send_from_directory
from flask_cors import CORS

logger = logging.getLogger(__name__)


def create_app(
    mcp_server_url: str = "http://localhost:3456",
    chroma_dir: str | None = None,
    static_dir: str | None = None,
) -> Flask:
    """Create and configure the Flask application.

    Args:
        mcp_server_url: URL of the FastMCP server for write operations.
        chroma_dir: ChromaDB data directory (shared with MCP server).
        static_dir: Path to Vue dist/ directory for static file serving.
    """
    app = Flask(__name__)
    CORS(app)

    # Initialize services.
    from mcp_tools.web.chroma_reader import ChromaReader
    from mcp_tools.web.mcp_client import MCPClient

    app.config["MCP_CLIENT"] = MCPClient(base_url=mcp_server_url)
    app.config["CHROMA_READER"] = ChromaReader(persist_dir=chroma_dir)

    # Register routes.
    from mcp_tools.web.routes.kb import kb_bp
    app.register_blueprint(kb_bp)

    # Serve Vue static files.
    # Resolve relative paths against project root (parent of src/).
    _project_root = Path(__file__).resolve().parent.parent.parent.parent
    _static_dir = static_dir or str(_project_root / "web" / "dist")
    # Make relative paths resolve from project root.
    _static_path = Path(_static_dir)
    if not _static_path.is_absolute():
        _static_path = _project_root / _static_path
    _static_dir = str(_static_path.resolve())
    app.config["STATIC_DIR"] = _static_dir

    logger.info("Static files: %s (exists=%s)", _static_dir, _static_path.exists())

    @app.route("/")
    def serve_index():
        return send_from_directory(_static_dir, "index.html")

    @app.route("/<path:path>")
    def serve_static(path):
        """Serve static files; fall back to index.html for SPA routing."""
        file_path = Path(_static_dir) / path
        if file_path.is_file():
            return send_from_directory(_static_dir, path)
        return send_from_directory(_static_dir, "index.html")

    # Cleanup on shutdown.
    @app.teardown_appcontext
    def cleanup(exception=None):
        pass  # MCP client cleanup handled at process exit.

    logger.info("Flask app created (MCP=%s, chroma=%s)", mcp_server_url, chroma_dir)
    return app

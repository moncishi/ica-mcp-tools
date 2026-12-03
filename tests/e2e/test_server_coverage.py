"""Coverage-targeted tests for server module internals."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


def test_discover_plugins():
    """_discover_plugins calls discover_user_plugins with scan path."""
    from mcp_tools.config import AppConfig
    from mcp_tools.server import _discover_plugins

    mcp = MagicMock()
    config = AppConfig(port=3456, plugin_scan_path="./extensions/")

    with patch("mcp_tools.plugin.discover_user_plugins") as mock_discover:
        _discover_plugins(mcp, config)
        mock_discover.assert_called_once_with(mcp, "./extensions/")


def test_create_app_with_config():
    """create_app with explicit config returns named app."""
    from mcp_tools.config import AppConfig
    from mcp_tools.server import create_app

    app = create_app(AppConfig(port=3456))
    assert app.name == "Ica-mcp-default"

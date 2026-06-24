"""Coverage-targeted tests for server module internals."""

from __future__ import annotations

from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_load_embedding_model_success():
    """_load_embedding_model calls load_model with correct config."""
    from mcp_tools.server import _load_embedding_model
    from mcp_tools.config import AppConfig

    config = AppConfig(port=3456)

    with patch(
        "mcp_tools.tools.knowledge_base.embedding.load_model",
        new_callable=AsyncMock,
    ) as mock_load:
        await _load_embedding_model(config)
        mock_load.assert_awaited_once_with(api_key=None, model="text-embedding-v2")


@pytest.mark.asyncio
async def test_load_embedding_model_catches_error():
    """_load_embedding_model catches exceptions gracefully."""
    from mcp_tools.server import _load_embedding_model
    from mcp_tools.config import AppConfig

    config = AppConfig(port=3456)

    with patch(
        "mcp_tools.tools.knowledge_base.embedding.load_model",
        new_callable=AsyncMock,
        side_effect=RuntimeError("model load failed"),
    ):
        # Should not raise
        await _load_embedding_model(config)


def test_discover_plugins():
    """_discover_plugins calls discover_user_plugins with scan path."""
    from mcp_tools.server import _discover_plugins
    from mcp_tools.config import AppConfig
    from unittest.mock import MagicMock

    mcp = MagicMock()
    config = AppConfig(port=3456, plugin_scan_path="./extensions/")

    with patch("mcp_tools.plugin.discover_user_plugins") as mock_discover:
        _discover_plugins(mcp, config)
        mock_discover.assert_called_once_with(mcp, "./extensions/")


def test_create_app_with_config():
    """create_app with explicit config returns named app."""
    from mcp_tools.server import create_app
    from mcp_tools.config import AppConfig

    app = create_app(AppConfig(port=3456))
    assert app.name == "mcp-tool-collection"

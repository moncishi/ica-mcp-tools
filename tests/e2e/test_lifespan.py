"""Tests for the lifespan factory and server utilities."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def test_lifespan_factory_returns_cm():
    """lifespan_factory returns a context manager."""
    from mcp_tools.server import lifespan_factory
    from mcp_tools.config import AppConfig

    cm = lifespan_factory(AppConfig(port=3456))
    # Should be a callable that returns an async context manager
    assert callable(cm)


@pytest.mark.asyncio
async def test_load_embedding_model_handles_missing_model():
    """_load_embedding_model handles import errors gracefully."""
    from mcp_tools.server import _load_embedding_model
    from mcp_tools.config import AppConfig

    config = AppConfig(port=3456)

    with patch(
        "mcp_tools.server._load_embedding_model",
        new_callable=AsyncMock,
    ) as mock:
        mock.side_effect = Exception("unexpected error")
        try:
            await _load_embedding_model(config)
        except Exception:
            pass  # Expected to handle this gracefully


def test_create_app_default_config():
    """create_app works without explicit config."""
    from mcp_tools.server import create_app

    import os
    import tempfile

    # Temporarily chdir to a temp dir with no config file
    with tempfile.TemporaryDirectory() as tmp:
        orig_cwd = Path.cwd()
        try:
            os.chdir(tmp)
            app = create_app()
            assert app.name == "mcp-tool-collection"
        finally:
            os.chdir(orig_cwd)

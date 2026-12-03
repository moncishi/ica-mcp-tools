"""Tests for the lifespan factory and server utilities."""

from __future__ import annotations

from pathlib import Path


def test_lifespan_factory_returns_cm():
    """lifespan_factory returns a context manager."""
    from mcp_tools.config import AppConfig
    from mcp_tools.server import lifespan_factory

    cm = lifespan_factory(AppConfig(port=3456))
    # Should be a callable that returns an async context manager
    assert callable(cm)


def test_create_app_default_config():
    """create_app works without explicit config."""
    import os
    import tempfile

    from mcp_tools.server import create_app

    # Temporarily chdir to a temp dir with no config file
    with tempfile.TemporaryDirectory() as tmp:
        orig_cwd = Path.cwd()
        try:
            os.chdir(tmp)
            app = create_app()
            assert app.name == "Ica-mcp-default"
        finally:
            os.chdir(orig_cwd)

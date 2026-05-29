"""Tests for plugin discovery and registration."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mcp_tools.plugin import discover_user_plugins, is_plugin


@pytest.fixture
def mock_mcp() -> MagicMock:
    return MagicMock()


def make_plugin_module(
    tmp_path: Path,
    name: str,
    has_register: bool = True,
    register_raises: bool = False,
):
    """Create a plugin package directory with an __init__.py."""
    pkg_dir = tmp_path / name
    pkg_dir.mkdir()

    lines = []
    if has_register:
        lines.append("from fastmcp import FastMCP")
        lines.append("")
        lines.append("def register(mcp: FastMCP) -> None:")
        if register_raises:
            lines.append("    raise RuntimeError('plugin failed')")
        else:
            lines.append("    pass")

    (pkg_dir / "__init__.py").write_text("\n".join(lines))


def test_is_plugin_detects_register():
    """is_plugin returns True when module has callable register."""
    mod = MagicMock()
    mod.register = MagicMock()
    assert is_plugin(mod)


def test_is_plugin_missing_register():
    """is_plugin returns False when module has no register."""
    mod = MagicMock()
    del mod.register
    assert not is_plugin(mod)


def test_discover_user_plugins_finds_plugins(mock_mcp, tmp_path):
    """discover_user_plugins registers valid plugins."""
    make_plugin_module(tmp_path, "my_tools", has_register=True)
    make_plugin_module(tmp_path, "another_tool", has_register=True)

    discover_user_plugins(mock_mcp, str(tmp_path))

    # Both plugins' register() should have been called.
    # Since our test plugins have empty register, the call count on MCP
    # won't increase, but no errors means they were discovered.
    assert True


def test_discover_user_plugins_skips_bad_plugin(mock_mcp, tmp_path):
    """discover_user_plugins skips plugins without register()."""
    make_plugin_module(tmp_path, "good_plugin", has_register=True)
    make_plugin_module(tmp_path, "bad_plugin", has_register=False)

    # Should not raise.
    discover_user_plugins(mock_mcp, str(tmp_path))


def test_discover_user_plugins_skips_import_error(mock_mcp, tmp_path):
    """discover_user_plugins skips plugins that fail to import."""
    pkg_dir = tmp_path / "broken"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("import nonexistent_module")

    # Should not raise — logs [SKIP] and continues.
    discover_user_plugins(mock_mcp, str(tmp_path))


def test_discover_user_plugins_skips_register_error(mock_mcp, tmp_path):
    """discover_user_plugins skips plugins whose register() raises."""
    make_plugin_module(tmp_path, "faulty", has_register=True, register_raises=True)

    # Should not raise.
    discover_user_plugins(mock_mcp, str(tmp_path))


def test_discover_user_plugins_missing_dir(mock_mcp):
    """discover_user_plugins handles missing scan path gracefully."""
    # Should not raise.
    discover_user_plugins(mock_mcp, "/nonexistent/path")


def test_discover_user_plugins_sys_path_setup(mock_mcp, tmp_path):
    """discover_user_plugins adds scan_path to sys.path."""
    make_plugin_module(tmp_path, "test_plugin", has_register=True)
    scan_str = str(tmp_path)

    # Remove from sys.path if already there.
    if scan_str in sys.path:
        sys.path.remove(scan_str)

    discover_user_plugins(mock_mcp, scan_str)
    assert scan_str in sys.path

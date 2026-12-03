"""Plugin Protocol and automatic discovery of user plugins.

Each plugin is a sub-package under the configured scan path (default:
``extensions/``) that exports a ``register(mcp: FastMCP) -> None`` function.
"""

from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import sys
from pathlib import Path
from typing import Protocol

from fastmcp import FastMCP

logger = logging.getLogger(__name__)


class PluginProtocol(Protocol):
    """A plugin module must export a ``register`` function.

    The function receives a ``FastMCP`` instance and should call
    ``mcp.tool(fn, name=...)`` to register its tools.
    """

    def register(self, mcp: FastMCP) -> None: ...


def is_plugin(module: object) -> bool:
    """Return True if *module* exports a callable ``register``."""
    return hasattr(module, "register") and callable(module.register)


def _module_within(module: object, scan: Path) -> bool:
    """Return True when *module* was actually loaded from inside *scan*.

    ``import_module`` resolves against all of ``sys.path``, so a plugin whose
    name shadows a stdlib or third-party module (``json``, ``logging``) may
    silently resolve to the wrong one.  Requiring the resolved file/path to
    live under the scan directory turns that into an explicit skip.
    """
    locations: list[str] = []
    file = getattr(module, "__file__", None)
    if file:
        locations.append(file)
    locations.extend(str(p) for p in (getattr(module, "__path__", None) or []))

    scan_norm = os.path.normcase(str(scan)) + os.sep
    for loc in locations:
        try:
            loc_norm = os.path.normcase(str(Path(loc).resolve()))
        except OSError:
            continue
        if loc_norm.startswith(scan_norm):
            return True
    return False


def discover_user_plugins(
    mcp: FastMCP,
    scan_path: str = "./extensions/",
) -> list[object]:
    """Scan *scan_path* for plugin packages and register their tools.

    The *scan_path* directory is added to ``sys.path`` so that its
    subdirectories can be imported as top-level packages (e.g.
    ``extensions.my_plugin``).

    Failed plugins are skipped with a ``[SKIP]`` warning; the server
    continues unaffected.  Returns the successfully registered modules.
    """
    loaded: list[object] = []
    scan = Path(scan_path).resolve()

    if not scan.is_dir():
        logger.info("Plugin scan path '%s' does not exist — skipping.", scan)
        return loaded

    scan_str = str(scan)
    if scan_str not in sys.path:
        sys.path.insert(0, scan_str)

    for mod_info in pkgutil.iter_modules([scan_str]):
        module_name = mod_info.name
        try:
            mod = importlib.import_module(module_name)
        except Exception:
            logger.warning("[SKIP] Plugin '%s': import failed", module_name, exc_info=True)
            continue

        if not _module_within(mod, scan):
            logger.warning(
                "[SKIP] Plugin '%s': resolved to %s, outside the scan path "
                "(name shadows an existing module?)",
                module_name,
                getattr(mod, "__file__", "?"),
            )
            continue

        if not is_plugin(mod):
            logger.warning(
                "[SKIP] Plugin '%s': no callable 'register(mcp)' found", module_name
            )
            continue

        try:
            mod.register(mcp)  # type: ignore[union-attr]
            loaded.append(mod)
            logger.info("Plugin '%s' registered successfully.", module_name)
        except Exception:
            logger.warning(
                "[SKIP] Plugin '%s': register() raised an exception",
                module_name,
                exc_info=True,
            )

    return loaded

"""Entry point for the control-panel GUI (the installer runs ``pythonw run_gui.py``).

``run_gui.py``          → open the control panel
``run_gui.py --serve``  → run the MCP server only (spawned by the GUI)
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import traceback
from pathlib import Path

if not getattr(sys, "frozen", False):
    # Source-tree run (portable pythonw.exe): make ``mcp_tools`` and the
    # ``extensions`` package importable here AND in the ``-m mcp_tools.server``
    # child process (which inherits PYTHONPATH).
    _root = Path(__file__).resolve().parent
    for _p in (str(_root / "src"), str(_root)):
        if _p not in sys.path:
            sys.path.insert(0, _p)
    _pp = os.environ.get("PYTHONPATH", "")
    _add = os.pathsep.join(p for p in (str(_root / "src"), str(_root)) if p not in _pp.split(os.pathsep))
    os.environ["PYTHONPATH"] = (
        os.pathsep.join(x for x in (_add, _pp) if x) if (_add or _pp) else ""
    )
    # Never write .pyc caches (env propagates to the -m mcp_tools.server child):
    # the install tree stays byte-identical, so uninstall leaves no leftovers.
    sys.dont_write_bytecode = True
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


def _crash_log_path() -> Path:
    """Where uncaught errors land (next to the exe; writable)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "crash.log"
    return Path(__file__).resolve().parent / "crash.log"


def _report_crash(exc: BaseException) -> None:
    try:
        with open(_crash_log_path(), "a", encoding="utf-8") as fh:
            fh.write("".join(traceback.format_exception(exc)))
            fh.write("\n")
    except OSError:
        pass


def main() -> None:
    multiprocessing.freeze_support()
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "--serve":
            from mcp_tools.server import main as server_main

            server_main()
            return
        from mcp_tools.gui import main as gui_main

        gui_main()
    except SystemExit:
        raise
    except BaseException as exc:  # windowed exe: nothing prints anywhere
        _report_crash(exc)
        raise


if __name__ == "__main__":
    main()

"""File operations for the knowledge base (list, read, append).

Path traversal is prevented via ``Path.resolve().is_relative_to()``.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


_MAX_READ_SIZE = 10 * 1024 * 1024  # 10 MB
_MAX_APPEND_SIZE = 1 * 1024 * 1024  # 1 MB
_MAX_LIST_DEPTH = 5


def _resolve_safe(path: str, base_dir: str) -> Path:
    """Resolve *path* relative to *base_dir* and guard against traversal.

    Returns the resolved absolute Path.

    Raises:
        PermissionError: If the resolved path escapes *base_dir*.
        FileNotFoundError: If the resolved path does not exist for read
            operations (caller checks).
    """
    base = Path(base_dir).resolve(strict=True)
    target = (base / path).resolve()

    if not target.is_relative_to(base):
        raise PermissionError(f"Path traversal denied: {path}")

    return target


def list_files(
    directory: str = ".",
    base_dir: str = ".",
    max_depth: int = _MAX_LIST_DEPTH,
) -> str:
    """Return a directory-tree string, similar to ``tree`` output.

    Only plain files and directories are shown; depth is capped at
    *max_depth*.
    """
    try:
        resolved = _resolve_safe(directory, base_dir)
    except FileNotFoundError:
        return f"[ERROR] Directory not found: {directory}"

    if not resolved.is_dir():
        return f"[ERROR] Not a directory: {directory}"

    lines: list[str] = [str(resolved) + "/"]

    def _walk(current: Path, prefix: str, depth: int) -> None:
        if depth >= max_depth:
            return

        entries = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name))
        for i, entry in enumerate(entries):
            is_last = i == len(entries) - 1
            connector = "└── " if is_last else "├── "
            lines.append(prefix + connector + entry.name)

            if entry.is_dir():
                sub_prefix = prefix + ("    " if is_last else "│   ")
                _walk(entry, sub_prefix, depth + 1)

    _walk(resolved, "", 0)
    return "\n".join(lines)


def read_file(path: str, base_dir: str = ".") -> str:
    """Read and return the contents of *path*.

    Raises:
        PermissionError: If path traversal is detected.
        FileNotFoundError: If the file does not exist.
        ValueError: If the file exceeds the 10 MB limit.
    """
    resolved = _resolve_safe(path, base_dir)

    if not resolved.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not resolved.is_file():
        raise IsADirectoryError(f"Not a file: {path}")

    size = resolved.stat().st_size
    if size > _MAX_READ_SIZE:
        raise ValueError(
            f"File too large ({size} bytes); maximum is {_MAX_READ_SIZE} bytes"
        )

    try:
        return resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return resolved.read_text(encoding="latin-1")


def append_file(path: str, content: str, base_dir: str = ".") -> str:
    """Append *content* to the file at *path*.

    Creates the file (and parent directories) if it does not exist.

    Raises:
        PermissionError: If path traversal is detected.
        ValueError: If *content* exceeds the 1 MB limit.
    """
    if len(content.encode("utf-8")) > _MAX_APPEND_SIZE:
        raise ValueError(
            f"Content too large ({len(content)} chars); "
            f"maximum is {_MAX_APPEND_SIZE} bytes"
        )

    resolved = _resolve_safe(path, base_dir)
    resolved.parent.mkdir(parents=True, exist_ok=True)

    with open(resolved, "a", encoding="utf-8") as fh:
        fh.write(content)

    return f"Appended {len(content)} characters to {path}"

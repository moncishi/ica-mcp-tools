"""Read-only host filesystem & process inspection tools.

Provides safe, read-only capabilities inspired by Desktop Commander without
requiring Node.js or exposing shell execution / file writes:

  - ``host_list_directory``  — list directory entries (depth-bounded)
  - ``host_read_file``       — read text lines by offset/limit or tail
  - ``host_search_files``    — glob/filename search under allowed roots
  - ``host_search_content``  — literal or regex text search with context lines
  - ``host_file_info``       — metadata + optional MD5/SHA-256 checksums
  - ``host_list_processes``  — read-only running process list (optional filter)

Security boundary:
  All filesystem paths are resolved via ``Path.resolve()`` and must stay
  within ``staging_dir`` or an explicitly configured ``readonly_allowed_dirs``
  root.  Binary files are skipped during text reads/searches, and responses
  are bounded in bytes and line counts.
"""

from __future__ import annotations

import asyncio
import collections
import datetime
import fnmatch
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.config import AppConfig, get_config

MAX_READ_LINES = 500
MAX_READ_BYTES = 64 * 1024
MAX_SEARCH_FILE_BYTES = 16 * 1024 * 1024  # 16 MB per file in content search
MAX_HASH_FILE_BYTES = 512 * 1024 * 1024   # 512 MB cap for on-demand hashing


def _allowed_roots(cfg: AppConfig) -> list[Path]:
    """Return deduplicated resolved root directories allowed for read-only access.

    Order defines the default base directory for empty / relative paths:
    ``project_dir`` (when configured) takes precedence over ``staging_dir``,
    followed by any extra ``readonly_allowed_dirs``.
    """
    raw_dirs: list[str] = []
    project_dir = str(getattr(cfg, "project_dir", "") or "").strip()
    if project_dir:
        raw_dirs.append(project_dir)
    raw_dirs.append(cfg.staging_dir)
    for item in getattr(cfg, "readonly_allowed_dirs", None) or ():
        s = str(item).strip()
        if s:
            raw_dirs.append(s)

    roots: list[Path] = []
    seen: set[str] = set()
    for d in raw_dirs:
        p = Path(d).resolve()
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            roots.append(p)
    return roots


def _is_under_root(candidate: Path, root: Path) -> bool:
    """Case-aware containment check (handles Windows drive/path case)."""
    cand_norm = os.path.normcase(str(candidate))
    root_norm = os.path.normcase(str(root))
    try:
        return os.path.commonpath([cand_norm, root_norm]) == root_norm
    except ValueError:
        # Different drives on Windows
        return False


def resolve_readonly_path(raw_path: str, cfg: AppConfig) -> Path:
    """Resolve *raw_path* and verify it falls inside allowed read-only roots.

    Empty *raw_path* maps to ``project_dir`` when configured (else ``staging_dir``).
    Relative paths are resolved against that default root.  Raises ``ValueError`` when outside allowed roots.
    """
    roots = _allowed_roots(cfg)
    base = roots[0]
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return base

    p = Path(cleaned)
    target = (base / p).resolve() if not p.is_absolute() else p.resolve()

    for root in roots:
        if _is_under_root(target, root):
            return target

    allowed_str = ", ".join(str(r) for r in roots)
    raise ValueError(
        f"Path {raw_path!r} resolves outside allowed read-only directories ({allowed_str})"
    )


def _fmt_mtime(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _is_binary_sample(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample:
        return True
    # Heuristic: >30% non-text control bytes
    text_bytes = set(range(0x20, 0x7F)) | {7, 8, 9, 10, 12, 13, 27}
    non_text = sum(1 for b in sample if b not in text_bytes and b < 0x80)
    return (non_text / len(sample)) > 0.30


def _is_binary_file(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return _is_binary_sample(fh.read(4096))
    except OSError:
        return True


def list_directory_sync(
    cfg: AppConfig,
    path: str = "",
    max_depth: int = 1,
    include_hidden: bool = False,
    max_entries: int = 200,
) -> dict[str, Any]:
    target = resolve_readonly_path(path, cfg)
    if not target.exists():
        raise FileNotFoundError(f"Directory not found: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {target}")

    depth_cap = max(1, min(int(max_depth), 4))
    entry_cap = max(1, min(int(max_entries), 1000))
    entries: list[dict[str, Any]] = []
    truncated = False

    def _walk(cur: Path, depth: int) -> None:
        nonlocal truncated
        try:
            children = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            return
        for child in children:
            if not include_hidden and child.name.startswith("."):
                continue
            if len(entries) >= entry_cap:
                truncated = True
                return
            try:
                st = child.stat()
                is_dir = child.is_dir()
                rel = str(child.relative_to(target)).replace("\\", "/")
                entries.append(
                    {
                        "name": rel,
                        "type": "dir" if is_dir else "file",
                        "size": 0 if is_dir else st.st_size,
                        "modified": _fmt_mtime(st.st_mtime),
                    }
                )
            except OSError:
                continue
            if is_dir and depth < depth_cap and not child.is_symlink():
                _walk(child, depth + 1)

    _walk(target, 1)
    return {
        "path": str(target),
        "entries": entries,
        "count": len(entries),
        "truncated": truncated,
    }


def read_file_sync(
    cfg: AppConfig,
    path: str,
    offset: int = 1,
    limit: int = 200,
    tail: int = 0,
) -> dict[str, Any]:
    target = resolve_readonly_path(path, cfg)
    if not target.exists():
        raise FileNotFoundError(f"File not found: {target}")
    if not target.is_file():
        raise IsADirectoryError(f"Not a regular file: {target}")
    if _is_binary_file(target):
        raise ValueError(
            f"Refusing to read binary file as text: {target.name} "
            "(use host_file_info for metadata/hashes or file_get for base64)"
        )

    line_cap = max(1, min(int(limit), MAX_READ_LINES))
    tail_n = max(0, min(int(tail), MAX_READ_LINES))
    start_line = max(1, int(offset))

    total_lines = 0
    selected: list[tuple[int, str]] = []
    truncated_by_bytes = False
    has_more = False

    with open(target, encoding="utf-8", errors="replace") as fh:
        if tail_n > 0:
            ring: collections.deque[tuple[int, str]] = collections.deque(maxlen=tail_n)
            for idx, line in enumerate(fh, 1):
                total_lines = idx
                ring.append((idx, line.rstrip("\r\n")))
            raw_selected = list(ring)
            # Keep tail bounded by MAX_READ_BYTES (drop oldest lines if needed)
            acc = 0
            kept_rev: list[tuple[int, str]] = []
            for item in reversed(raw_selected):
                sz = len(item[1].encode("utf-8")) + 1
                if acc + sz > MAX_READ_BYTES and kept_rev:
                    truncated_by_bytes = True
                    break
                acc += sz
                kept_rev.append(item)
            selected = list(reversed(kept_rev))
        else:
            acc = 0
            for idx, line in enumerate(fh, 1):
                total_lines = idx
                if idx < start_line:
                    continue
                if len(selected) >= line_cap:
                    has_more = True
                    continue
                clean = line.rstrip("\r\n")
                sz = len(clean.encode("utf-8")) + 1
                if acc + sz > MAX_READ_BYTES and selected:
                    truncated_by_bytes = True
                    has_more = True
                    continue
                acc += sz
                selected.append((idx, clean))

    first_no = selected[0][0] if selected else 0
    last_no = selected[-1][0] if selected else 0
    content = "\n".join(text for _, text in selected)
    return {
        "path": str(target),
        "total_lines": total_lines,
        "start_line": first_no,
        "end_line": last_no,
        "returned_lines": len(selected),
        "has_more": has_more,
        "truncated_by_bytes": truncated_by_bytes,
        "content": content,
    }


def search_files_sync(
    cfg: AppConfig,
    pattern: str,
    path: str = "",
    max_results: int = 100,
) -> dict[str, Any]:
    if not (pattern or "").strip():
        raise ValueError("pattern must be non-empty")
    target = resolve_readonly_path(path, cfg)
    if not target.exists():
        raise FileNotFoundError(f"Directory not found: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {target}")

    cap = max(1, min(int(max_results), 500))
    matches: list[dict[str, Any]] = []
    truncated = False
    pat_lower = pattern.strip().lower()

    for root, dirs, files in os.walk(target):
        dirs.sort()
        files.sort()
        for fname in files:
            rel_path = Path(root, fname).relative_to(target)
            rel_posix = str(rel_path).replace("\\", "/")
            if fnmatch.fnmatch(fname.lower(), pat_lower) or fnmatch.fnmatch(
                rel_posix.lower(), pat_lower
            ):
                if len(matches) >= cap:
                    truncated = True
                    break
                full = Path(root, fname)
                try:
                    st = full.stat()
                    matches.append(
                        {
                            "path": rel_posix,
                            "size": st.st_size,
                            "modified": _fmt_mtime(st.st_mtime),
                        }
                    )
                except OSError:
                    continue
        if truncated:
            break

    return {
        "root": str(target),
        "pattern": pattern,
        "matches": matches,
        "count": len(matches),
        "truncated": truncated,
    }


def search_content_sync(
    cfg: AppConfig,
    query: str,
    path: str = "",
    is_regex: bool = False,
    ignore_case: bool = True,
    file_glob: str = "*",
    context_lines: int = 0,
    max_matches: int = 100,
) -> dict[str, Any]:
    if not query:
        raise ValueError("query must be non-empty")
    target = resolve_readonly_path(path, cfg)
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")

    flags = re.IGNORECASE if ignore_case else 0
    try:
        regex = re.compile(query if is_regex else re.escape(query), flags)
    except re.error as exc:
        raise ValueError(f"Invalid regex: {exc}") from exc

    cap = max(1, min(int(max_matches), 500))
    ctx = max(0, min(int(context_lines), 5))
    glob_lower = (file_glob or "*").strip().lower()

    if target.is_file():
        files_iter = [target]
        base_root = target.parent
    else:
        files_iter = []
        base_root = target
        for root, dirs, files in os.walk(target):
            dirs.sort()
            files.sort()
            for fname in files:
                if fnmatch.fnmatch(fname.lower(), glob_lower):
                    files_iter.append(Path(root, fname))

    matches: list[dict[str, Any]] = []
    files_scanned = 0
    truncated = False

    for fpath in files_iter:
        if len(matches) >= cap:
            truncated = True
            break
        try:
            if fpath.stat().st_size > MAX_SEARCH_FILE_BYTES:
                continue
        except OSError:
            continue
        if _is_binary_file(fpath):
            continue

        files_scanned += 1
        rel_str = str(fpath.relative_to(base_root)).replace("\\", "/")
        try:
            with open(fpath, encoding="utf-8", errors="replace") as fh:
                lines = [ln.rstrip("\r\n") for ln in fh]
        except OSError:
            continue

        for idx, line in enumerate(lines):
            if regex.search(line):
                if len(matches) >= cap:
                    truncated = True
                    break
                item: dict[str, Any] = {
                    "file": rel_str,
                    "line": idx + 1,
                    "text": line[:400],
                }
                if ctx > 0:
                    start_c = max(0, idx - ctx)
                    end_c = min(len(lines), idx + ctx + 1)
                    item["context"] = [
                        f"{i + 1}: {lines[i][:300]}" for i in range(start_c, end_c)
                    ]
                matches.append(item)

    return {
        "root": str(target),
        "query": query,
        "files_scanned": files_scanned,
        "matches": matches,
        "count": len(matches),
        "truncated": truncated,
    }


def file_info_sync(
    cfg: AppConfig,
    path: str,
    include_hash: bool = False,
) -> dict[str, Any]:
    target = resolve_readonly_path(path, cfg)
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")
    st = target.stat()
    is_file = target.is_file()
    info: dict[str, Any] = {
        "path": str(target),
        "type": "file" if is_file else "dir" if target.is_dir() else "other",
        "size": st.st_size if is_file else 0,
        "modified": _fmt_mtime(st.st_mtime),
        "created": _fmt_mtime(st.st_ctime),
    }
    if include_hash and is_file:
        if st.st_size > MAX_HASH_FILE_BYTES:
            raise ValueError(
                f"File too large for hashing ({st.st_size} bytes > {MAX_HASH_FILE_BYTES})"
            )
        md5 = hashlib.md5()
        sha256 = hashlib.sha256()
        with open(target, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                md5.update(chunk)
                sha256.update(chunk)
        info["md5"] = md5.hexdigest()
        info["sha256"] = sha256.hexdigest()
    return info


def list_processes_sync(
    name_filter: str = "",
    max_results: int = 100,
) -> dict[str, Any]:
    try:
        import psutil
    except ImportError as exc:
        raise RuntimeError("psutil is not installed in this environment") from exc

    cap = max(1, min(int(max_results), 500))
    needle = (name_filter or "").strip().lower()
    procs: list[dict[str, Any]] = []
    truncated = False

    for proc in psutil.process_iter(["pid", "name", "status", "cmdline"]):
        try:
            info = proc.info
            name = str(info.get("name") or "")
            cmdline_list = info.get("cmdline") or []
            cmdline = " ".join(str(x) for x in cmdline_list)[:240]
            if needle and needle not in name.lower() and needle not in cmdline.lower():
                continue
            if len(procs) >= cap:
                truncated = True
                break
            procs.append(
                {
                    "pid": info.get("pid"),
                    "name": name,
                    "status": str(info.get("status") or ""),
                    "cmdline": cmdline,
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    procs.sort(key=lambda x: (x["name"].lower(), x["pid"] or 0))
    return {
        "processes": procs,
        "count": len(procs),
        "truncated": truncated,
    }


def register(mcp: FastMCP) -> None:
    """Register read-only host inspection tools on *mcp*."""

    @mcp.tool(name="host_list_directory")
    async def host_list_directory(
        path: str = "",
        max_depth: int = 1,
        include_hidden: bool = False,
        max_entries: int = 200,
    ) -> dict[str, Any]:
        """List files and subdirectories inside allowed read-only directories.

        Defaults to ``staging_dir`` when *path* is empty.  Paths must stay within
        ``staging_dir`` or ``readonly_allowed_dirs``.
        """
        try:
            return await asyncio.to_thread(
                list_directory_sync,
                get_config(),
                path,
                max_depth,
                include_hidden,
                max_entries,
            )
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(name="host_read_file")
    async def host_read_file(
        path: str,
        offset: int = 1,
        limit: int = 200,
        tail: int = 0,
    ) -> dict[str, Any]:
        """Read a UTF-8 text file inside allowed read-only directories.

        Supports 1-based *offset* + *limit* (up to 500 lines / 64 KB) or
        *tail* > 0 to read the last N lines (ideal for large serial capture logs).
        Refuses binary files.
        """
        try:
            return await asyncio.to_thread(
                read_file_sync, get_config(), path, offset, limit, tail
            )
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(name="host_search_files")
    async def host_search_files(
        pattern: str,
        path: str = "",
        max_results: int = 100,
    ) -> dict[str, Any]:
        """Search for files matching a glob *pattern* (e.g. ``*.bin``, ``*serial*.log``)."""
        try:
            return await asyncio.to_thread(
                search_files_sync, get_config(), pattern, path, max_results
            )
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(name="host_search_content")
    async def host_search_content(
        query: str,
        path: str = "",
        is_regex: bool = False,
        ignore_case: bool = True,
        file_glob: str = "*",
        context_lines: int = 0,
        max_matches: int = 100,
    ) -> dict[str, Any]:
        """Search text content (literal or regex) across files in allowed directories.

        Automatically skips binary files and files larger than 16 MB.
        """
        try:
            return await asyncio.to_thread(
                search_content_sync,
                get_config(),
                query,
                path,
                is_regex,
                ignore_case,
                file_glob,
                context_lines,
                max_matches,
            )
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(name="host_file_info")
    async def host_file_info(
        path: str,
        include_hash: bool = False,
    ) -> dict[str, Any]:
        """Inspect file/directory metadata and optional MD5/SHA-256 checksums."""
        try:
            return await asyncio.to_thread(
                file_info_sync, get_config(), path, include_hash
            )
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(name="host_list_processes")
    async def host_list_processes(
        name_filter: str = "",
        max_results: int = 100,
    ) -> dict[str, Any]:
        """List running host processes (read-only), optionally filtered by name/cmdline."""
        try:
            return await asyncio.to_thread(
                list_processes_sync, name_filter, max_results
            )
        except Exception as exc:
            raise ToolError(str(exc)) from exc

# Adapted from sirMackk/py3tftp (MIT License, Copyright (c) 2016 sirMackk)
"""Safe root-scoped file readers and writers for the builtin TFTP server."""

from __future__ import annotations

import os
from pathlib import Path

from .netascii import Netascii


def sanitize_fname(fname: str | bytes, root_dir: str | Path | None = None) -> Path:
    """Resolve *fname* strictly inside *root_dir* (defaults to CWD)."""
    base = Path(root_dir).resolve() if root_dir else Path.cwd().resolve()
    rel = os.fsdecode(fname).lstrip("/\\")
    if not rel:
        raise FileNotFoundError("empty filename")
    # Treat backslash separators sent by Windows clients consistently on POSIX too
    rel = rel.replace("\\", "/")
    candidate = (base / rel).resolve()

    base_cmp = os.path.normcase(str(base))
    cand_cmp = os.path.normcase(str(candidate))
    try:
        common = os.path.commonpath([base_cmp, cand_cmp])
    except ValueError:
        raise PermissionError(f"Path escapes TFTP root: {rel!r}") from None
    if common != base_cmp or cand_cmp == base_cmp:
        raise PermissionError(f"Path escapes TFTP root: {rel!r}")

    if candidate.is_reserved():
        raise PermissionError(f"Reserved filename rejected: {rel!r}")
    return candidate


class FileReader:
    """Chunked reader closing its handle automatically at EOF or teardown."""

    def __init__(
        self,
        fname: str | bytes,
        chunk_size: int = 0,
        mode: bytes | None = None,
        root_dir: str | Path | None = None,
    ) -> None:
        self._f = None
        self.fname = sanitize_fname(fname, root_dir=root_dir)
        self.chunk_size = chunk_size
        self._f = self.fname.open("rb")
        self.finished = False

        if mode == b"netascii":
            self._f = Netascii(self._f)

    def file_size(self) -> int:
        return self.fname.stat().st_size

    def read_chunk(self, size: int | None = None) -> bytes:
        chunk_len = size or self.chunk_size
        if self.finished:
            return b""
        data = self._f.read(chunk_len)
        if not data or (chunk_len > 0 and len(data) < chunk_len):
            self.close()
            self.finished = True
        return data

    def close(self) -> None:
        if self._f and not self._f.closed:
            try:
                self._f.close()
            except OSError:
                pass

    def __del__(self) -> None:
        self.close()


class FileWriter:
    """Chunked writer scoped strictly to *root_dir*."""

    def __init__(
        self,
        fname: str | bytes,
        chunk_size: int,
        mode: bytes | None = None,
        root_dir: str | Path | None = None,
    ) -> None:
        self._f = None
        self.fname = sanitize_fname(fname, root_dir=root_dir)
        self.chunk_size = chunk_size
        self.fname.parent.mkdir(parents=True, exist_ok=True)
        # Allow overwriting in test/upgrade upload flows like tftpd32 does.
        self._f = self.fname.open("wb")

        if mode == b"netascii":
            self._f = Netascii(self._f)

    def write_chunk(self, data: bytes) -> int | None:
        written = self._f.write(data)
        if not data or len(data) < self.chunk_size:
            self.close()
        return written

    def close(self) -> None:
        if self._f and not self._f.closed:
            try:
                self._f.close()
            except OSError:
                pass

    def __del__(self) -> None:
        self.close()

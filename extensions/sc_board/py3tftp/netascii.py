# Adapted from sirMackk/py3tftp (MIT License, Copyright (c) 2016 sirMackk)
"""Netascii line-ending translation helper."""

from __future__ import annotations

import os
import re

CR = b"\x0d"
LF = b"\x0a"
CRLF = CR + LF
NUL = b"\x00"
CRNUL = CR + NUL
NL = os.linesep.encode("ascii") if isinstance(os.linesep, str) else os.linesep


def _multiple_replace(adict: dict[bytes, bytes]):
    rx = re.compile(b"|".join(map(re.escape, adict)))

    def _prototype(data: bytes) -> bytes:
        return rx.sub(lambda match: adict[match.group(0)], data)

    return _prototype


class Netascii:
    """File-like wrapper converting between host newlines and TFTP netascii."""

    from_netascii = staticmethod(_multiple_replace({CRLF: NL, CRNUL: CR}))
    to_netascii = staticmethod(_multiple_replace({NL: CRLF, CR: CRNUL}))

    def __init__(self, reader) -> None:
        self._reader = reader
        self._buffer = b""

    def read(self, size: int) -> bytes:
        buffer_size = len(self._buffer) if self._buffer else 0
        data = self._buffer + self.to_netascii(self._reader.read(max(0, size - buffer_size)))
        self._buffer = data[size:]
        return data[:size]

    def write(self, data: bytes) -> None:
        if self._buffer:
            data = self._buffer + data
            self._buffer = b""
        if data[-1:] == CR:
            self._buffer = data[-1:]
            data = data[:-1]
        self._reader.write(self.from_netascii(data))

    def close(self) -> None:
        self._reader.close()

    @property
    def closed(self) -> bool:
        return self._reader.closed

    def flush(self) -> None:
        self._reader.flush()

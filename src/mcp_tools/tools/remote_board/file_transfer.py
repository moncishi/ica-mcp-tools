"""Chunked base64 file transfer for serial / Telnet.

Divides a file into base64 chunks (``chunkSize=2000`` chars each), echoes
them to a temporary file on the remote, and decodes with ``base64 -d``.

Works over any transport that provides ``send()`` / ``recv()`` or
``execute()``.
"""

from __future__ import annotations

import base64
import logging
import time
from typing import Any

from mcp_tools.tools.remote_board.protocol import TransferResult

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 2000


def _parse_int(text: str) -> int | None:
    """First integer in *text*, or None when there is none.

    ``wc -c`` over a chatty serial console can come back with the count
    mixed into echoed output; taking the last numeric token would then be
    wrong, so callers only act on a clean single-number answer.
    """
    tokens = text.split()
    if len(tokens) == 1:
        try:
            return int(tokens[0])
        except ValueError:
            return None
    return None


async def upload_base64(
    transport: Any,
    local: str,
    remote: str,
) -> TransferResult:
    """Upload *local* to *remote* via chunked base64 over *transport*."""
    import os as _os

    start = time.monotonic()
    size = _os.path.getsize(local)

    with open(local, "rb") as fh:
        raw = fh.read()

    b64 = base64.b64encode(raw).decode("ascii")
    tmp = f"/tmp/__rb_upload_{int(start)}.b64"

    try:
        # Write chunks to remote temp file.
        for i in range(0, len(b64), _CHUNK_SIZE):
            chunk = b64[i : i + _CHUNK_SIZE]
            cmd = f"echo '{chunk}' >> {tmp}"
            await transport.execute(cmd, timeout=30.0)

        # Verify the remote temp file got every base64 character.  Without
        # this a dropped ``echo`` (flow control, line loss) silently produces
        # a truncated file while the tool still reports success.
        check = await transport.execute(f"wc -c < {tmp}", timeout=30.0)
        remote_bytes = _parse_int(check.output)
        if remote_bytes is not None and remote_bytes < len(b64):
            raise RuntimeError(
                f"remote temp file truncated: {remote_bytes} < {len(b64)} "
                "base64 chars"
            )

        # Decode on remote.
        await transport.execute(f"base64 -d {tmp} > {remote}", timeout=60.0)
    finally:
        # Always clean up the temp file, even when a step above failed.
        try:
            await transport.execute(f"rm {tmp}", timeout=10.0)
        except Exception:  # cleanup must not mask the original error
            logger.warning("upload_base64: failed to remove %s", tmp)

    duration = (time.monotonic() - start) * 1000
    return TransferResult(bytes_transferred=size, duration_ms=duration)


async def download_base64(
    transport: Any,
    remote: str,
    local: str,
) -> TransferResult:
    """Download *remote* to *local* via chunked base64 over *transport*."""
    start = time.monotonic()
    tmp = f"/tmp/__rb_download_{int(start)}.b64"

    # Encode on remote.
    result = await transport.execute(
        f"base64 {remote} > {tmp} && wc -c < {tmp}", timeout=60.0
    )

    # Try to get size from output.
    try:
        expected_size = int(result.output.strip().split("\n")[-1].strip())
    except (ValueError, IndexError):
        expected_size = 0

    # Read chunks.
    b64_data = ""
    chunk_num = 0
    bytes_read = 0
    while True:
        chunk_result = await transport.execute(
            f"dd if={tmp} bs=2000 skip={chunk_num} count=1 2>/dev/null",
            timeout=30.0,
        )
        chunk = chunk_result.output
        if not chunk:
            break
        b64_data += chunk
        bytes_read += len(chunk)
        chunk_num += 1
        if expected_size > 0 and bytes_read >= expected_size:
            break

    # Decode and save locally.
    try:
        raw = base64.b64decode(b64_data.strip())
    except Exception as exc:
        raise RuntimeError(f"Base64 decode failed: {exc}") from exc

    with open(local, "wb") as fh:
        fh.write(raw)

    # Clean up remote temp.
    await transport.execute(f"rm {tmp}", timeout=10.0)

    duration = (time.monotonic() - start) * 1000
    return TransferResult(bytes_transferred=len(raw), duration_ms=duration)

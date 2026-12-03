"""Two-hop file relay from an SSH source through MCP to an SSH target."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import time
from typing import Any

import paramiko
from scp import SCPClient


def pull_from_source(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    source_path: str,
    local_path: str,
    timeout: float,
    key_filename: str = "",
) -> tuple[int, str, str]:
    """SCP ``source_path`` off an SSH host into ``local_path`` (blocking).

    Shared by ``ssh_relay_upload`` and the ``file_pull`` extension tool.
    Returns ``(size_bytes, md5_hex, sha256_hex)``. Runs in a thread — never
    call it directly from the event loop.
    """
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        connect_kwargs: dict[str, Any] = {
            "hostname": host,
            "port": port,
            "username": username,
            "password": password or None,
            "timeout": timeout,
            "look_for_keys": not bool(password),
            "allow_agent": not bool(password),
        }
        if key_filename:
            connect_kwargs["key_filename"] = key_filename
        client.connect(**connect_kwargs)
        transport = client.get_transport()
        if transport is None:
            raise RuntimeError("SSH transport is not available")
        with SCPClient(transport, socket_timeout=timeout) as scp:
            scp.get(source_path, local_path=local_path)
    finally:
        client.close()

    return os.path.getsize(local_path), _hash_file(local_path, "md5"), _hash_file(local_path, "sha256")


async def relay_upload(
    target_connection: Any,
    *,
    source_host: str,
    source_port: int,
    source_username: str,
    source_password: str,
    source_path: str,
    target_path: str,
    timeout: float,
    source_key_path: str = "",
) -> dict[str, Any]:
    """Pull a source file over traditional SCP, then upload it to target."""
    if not source_host:
        raise ValueError("source_host is required")
    if not source_username:
        raise ValueError("source_username is required")
    if not source_path:
        raise ValueError("source_path is required")
    if not target_path:
        raise ValueError("remote_path is required")
    if source_port < 1 or source_port > 65535:
        raise ValueError(f"invalid source_port: {source_port}")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    with tempfile.TemporaryDirectory(prefix="ica-mcp-relay-") as temp_dir:
        local_path = os.path.join(temp_dir, "payload")

        pull_started = time.monotonic()
        pull_kwargs: dict[str, Any] = {
            "host": source_host,
            "port": source_port,
            "username": source_username,
            "password": source_password,
            "source_path": source_path,
            "local_path": local_path,
            "timeout": timeout,
        }
        if source_key_path:
            pull_kwargs["key_filename"] = source_key_path
        size, md5, sha256 = await asyncio.to_thread(pull_from_source, **pull_kwargs)
        pull_duration_ms = (time.monotonic() - pull_started) * 1000

        target_result = await target_connection.upload(local_path, target_path)
        if target_result.bytes_transferred != size:
            raise RuntimeError(
                "target byte count mismatch: "
                f"expected {size}, got {target_result.bytes_transferred}"
            )

        return {
            "bytes_transferred": size,
            "md5": md5,
            "sha256": sha256,
            "source_pull_duration_ms": pull_duration_ms,
            "target_upload_duration_ms": target_result.duration_ms,
            "temporary_file_deleted": True,
        }


def _hash_file(path: str, algorithm: str) -> str:
    digest = hashlib.new(algorithm)
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

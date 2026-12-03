"""Tests for two-hop SSH file relay."""

from __future__ import annotations

import hashlib
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import TransferResult
from mcp_tools.tools.remote_board.relay import relay_upload


@pytest.mark.asyncio
async def test_relay_upload_pulls_then_uploads_and_cleans_temp_file():
    payload = b"relay payload"
    source_client = MagicMock()
    source_transport = MagicMock()
    source_client.get_transport.return_value = source_transport
    scp = MagicMock()
    scp_client = MagicMock()
    scp_client.return_value.__enter__.return_value = scp
    relayed_paths: list[str] = []

    def fake_get(source_path, local_path):
        assert source_path == "/build/package.ipk"
        with open(local_path, "wb") as stream:
            stream.write(payload)

    scp.get.side_effect = fake_get
    target = MagicMock()

    async def fake_upload(local_path, remote_path):
        assert remote_path == "/tmp/package.ipk"
        assert open(local_path, "rb").read() == payload
        relayed_paths.append(local_path)
        return TransferResult(
            bytes_transferred=len(payload), duration_ms=12.0
        )

    target.upload = AsyncMock(side_effect=fake_upload)

    async def run_in_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    with (
        patch("asyncio.to_thread", side_effect=run_in_thread),
        patch(
            "mcp_tools.tools.remote_board.relay.paramiko.SSHClient",
            return_value=source_client,
        ),
        patch("mcp_tools.tools.remote_board.relay.SCPClient", scp_client),
    ):
        result = await relay_upload(
            target,
            source_host="192.168.1.20",
            source_port=22,
            source_username="builder",
            source_password="secret",
            source_path="/build/package.ipk",
            target_path="/tmp/package.ipk",
            timeout=30.0,
        )

    source_client.connect.assert_called_once_with(
        hostname="192.168.1.20",
        port=22,
        username="builder",
        password="secret",
        timeout=30.0,
        look_for_keys=False,
        allow_agent=False,
    )
    scp_client.assert_called_once_with(source_transport, socket_timeout=30.0)
    assert result["bytes_transferred"] == len(payload)
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()
    assert relayed_paths and not os.path.exists(relayed_paths[0])


@pytest.mark.asyncio
async def test_relay_upload_cleans_temp_file_when_target_fails():
    source_client = MagicMock()
    source_client.get_transport.return_value = MagicMock()
    scp = MagicMock()
    scp_client = MagicMock()
    scp_client.return_value.__enter__.return_value = scp
    temp_paths: list[str] = []

    def fake_get(source_path, local_path):
        temp_paths.append(local_path)
        with open(local_path, "wb") as stream:
            stream.write(b"payload")

    scp.get.side_effect = fake_get
    target = MagicMock()
    target.upload = AsyncMock(side_effect=RuntimeError("ARM upload failed"))

    async def run_in_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    with (
        patch("asyncio.to_thread", side_effect=run_in_thread),
        patch(
            "mcp_tools.tools.remote_board.relay.paramiko.SSHClient",
            return_value=source_client,
        ),
        patch("mcp_tools.tools.remote_board.relay.SCPClient", scp_client),
        pytest.raises(RuntimeError, match="ARM upload failed"),
    ):
        await relay_upload(
            target,
            source_host="192.168.1.20",
            source_port=22,
            source_username="builder",
            source_password="secret",
            source_path="/build/package.ipk",
            target_path="/tmp/package.ipk",
            timeout=30.0,
        )

    assert temp_paths and not os.path.exists(temp_paths[0])


@pytest.mark.asyncio
async def test_relay_upload_passes_key_filename():
    payload = b"key-relay"
    source_client = MagicMock()
    source_client.get_transport.return_value = MagicMock()
    scp = MagicMock()
    scp.get.side_effect = lambda _src, local_path: open(local_path, "wb").write(payload)
    scp_client = MagicMock()
    scp_client.return_value.__enter__.return_value = scp

    target = MagicMock()
    target.upload = AsyncMock(
        return_value=TransferResult(bytes_transferred=len(payload), duration_ms=1.0)
    )

    async def run_in_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    with (
        patch("asyncio.to_thread", side_effect=run_in_thread),
        patch(
            "mcp_tools.tools.remote_board.relay.paramiko.SSHClient",
            return_value=source_client,
        ),
        patch("mcp_tools.tools.remote_board.relay.SCPClient", scp_client),
    ):
        await relay_upload(
            target,
            source_host="192.168.1.20",
            source_port=2222,
            source_username="builder",
            source_password="",
            source_path="/build/fw.bin",
            target_path="/tmp/fw.bin",
            timeout=30.0,
            source_key_path="/home/u/.ssh/id_ed25519",
        )

    source_client.connect.assert_called_once_with(
        hostname="192.168.1.20",
        port=2222,
        username="builder",
        password=None,
        timeout=30.0,
        look_for_keys=True,
        allow_agent=True,
        key_filename="/home/u/.ssh/id_ed25519",
    )

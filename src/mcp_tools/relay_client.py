"""Outbound bridge client for dc-cloudflare-server (Cloudflare Workers + DO).

拓扑：

    Remote AI Client (Gemini / Claude Code / Codex / MCP Inspector)
        │  MCP Streamable HTTP + OAuth 2.1（https://<worker>/d/<deviceId>/mcp）
        ▼
    Cloudflare Worker + DeviceRelayDO
        │  WebSocket 隧道（wss://<worker>/device/connect?deviceId=<relay_name>）
        ▼
    Test PC 本模块 ── JSON-RPC HTTP ──► 本地 FastMCP (relay_local_url)

运行方式：
    python -m mcp_tools.relay_client                 # 独立运行（读 config）
    python -m mcp_tools.relay_client --config X.json # 指定配置文件
server.py 在 config.relay_enabled 时也会后台启动本客户端。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
import uuid
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import websockets
from websockets.exceptions import ConnectionClosed

from mcp_tools import __version__
from mcp_tools.config import AppConfig, format_server_name, load_config

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_S = 25.0
PONG_TIMEOUT_S = 10.0
RECONNECT_BASE_S = 1.0
RECONNECT_MAX_S = 30.0
REPLACED_BACKOFF_S = 30.0
WS_CLOSE_REPLACED = 4001

MAX_WS_FRAME_BYTES = 900 * 1024
MAX_CHUNK_DATA_BYTES = 820 * 1024
MAX_ASSEMBLED_BYTES = 20 * 1024 * 1024
CHUNK_TTL_S = 30.0

RPC_ERR_LOCAL_MCP = -32004
MCP_PROTOCOL_VERSION = "2025-03-26"


def _resolve_device_id(config: AppConfig) -> str:
    return (config.relay_name or "").strip() or "default"


def _build_connect_url(config: AppConfig) -> str:
    """Append ``deviceId`` query parameter to ``relay_worker_url`` if absent."""
    parts = urlsplit(config.relay_worker_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    if "deviceId" not in query:
        query["deviceId"] = _resolve_device_id(config)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


def _build_connect_headers(config: AppConfig) -> dict[str, str]:
    """WebSocket handshake headers: Bearer device token for dc-cloudflare-server."""
    return {"Authorization": f"Bearer {config.relay_token}"}


def _split_string_by_utf8_bytes(text: str, max_bytes: int) -> list[str]:
    """Split *text* into slices whose UTF-8 byte length does not exceed *max_bytes*."""
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]

    slices: list[str] = []
    start = 0
    total_len = len(text)
    while start < total_len:
        end = min(total_len, start + max_bytes)
        candidate = text[start:end]
        byte_len = len(candidate.encode("utf-8"))
        while byte_len > max_bytes and end > start + 1:
            ratio = max_bytes / byte_len
            end = max(start + 1, start + int((end - start) * ratio * 0.95))
            candidate = text[start:end]
            byte_len = len(candidate.encode("utf-8"))
        slices.append(candidate)
        start = end
    return slices


def encode_with_chunking(
    msg: dict[str, Any], transfer_id: str | None = None
) -> list[str]:
    """Encode a wire message into one or more JSON frames (900 KB limit)."""
    raw = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)
    if len(raw.encode("utf-8")) <= MAX_WS_FRAME_BYTES:
        return [raw]

    parts = _split_string_by_utf8_bytes(raw, MAX_CHUNK_DATA_BYTES)
    tid = transfer_id or str(uuid.uuid4())
    total = len(parts)
    return [
        json.dumps(
            {
                "type": "chunk",
                "transferId": tid,
                "index": idx,
                "total": total,
                "data": part,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
        for idx, part in enumerate(parts)
    ]


class ChunkAssembler:
    """Reassemble incoming ``chunk`` wire frames from DeviceRelayDO."""

    def __init__(
        self,
        ttl_s: float = CHUNK_TTL_S,
        max_total_bytes: int = MAX_ASSEMBLED_BYTES,
    ) -> None:
        self._ttl_s = ttl_s
        self._max_total_bytes = max_total_bytes
        self._buffers: dict[str, dict[str, Any]] = {}

    def prune_expired(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        expired = [
            tid
            for tid, entry in self._buffers.items()
            if ts - entry["created_at"] > self._ttl_s
        ]
        for tid in expired:
            del self._buffers[tid]

    def push_frame(
        self, raw_frame: str, now: float | None = None
    ) -> dict[str, Any] | None:
        ts = time.monotonic() if now is None else now
        self.prune_expired(ts)

        parsed = json.loads(raw_frame)
        if not isinstance(parsed, dict):
            raise ValueError("Wire frame must be a JSON object")
        if parsed.get("type") != "chunk":
            return parsed

        tid = parsed.get("transferId")
        index = parsed.get("index")
        total = parsed.get("total")
        data = parsed.get("data")
        if (
            not isinstance(tid, str)
            or not tid
            or isinstance(index, bool)
            or not isinstance(index, int)
            or isinstance(total, bool)
            or not isinstance(total, int)
            or total <= 0
            or index < 0
            or index >= total
            or not isinstance(data, str)
        ):
            raise ValueError("Invalid chunk frame")

        entry = self._buffers.get(tid)
        if entry is None:
            entry = {
                "chunks": [None] * total,
                "received": 0,
                "total": total,
                "total_bytes": 0,
                "created_at": ts,
            }
            self._buffers[tid] = entry

        if entry["total"] != total:
            del self._buffers[tid]
            raise ValueError("Mismatched chunk total")

        if entry["chunks"][index] is None:
            entry["total_bytes"] += len(data.encode("utf-8"))
            if entry["total_bytes"] > self._max_total_bytes:
                del self._buffers[tid]
                raise ValueError("Assembled message exceeds maximum allowed size")
            entry["chunks"][index] = data
            entry["received"] += 1

        if entry["received"] < entry["total"]:
            return None

        del self._buffers[tid]
        full_raw = "".join(entry["chunks"])
        assembled = json.loads(full_raw)
        if not isinstance(assembled, dict):
            raise ValueError("Assembled wire message must be a JSON object")
        return assembled


def _parse_mcp_http_response(resp: httpx.Response) -> dict[str, Any]:
    """Extract a JSON-RPC response object from JSON or SSE Streamable HTTP body."""
    content_type = (resp.headers.get("content-type") or "").lower()
    text = resp.text.strip()
    if not text:
        return {}
    if "text/event-stream" in content_type:
        last_obj: dict[str, Any] | None = None
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if not payload:
                    continue
                try:
                    parsed = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    last_obj = parsed
        if last_obj is not None:
            return last_obj
        raise ValueError("Empty SSE response from local MCP server")

    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Local MCP response is not a JSON object")
    return parsed


def _log_task_error(task: asyncio.Task) -> None:
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        logger.warning("Bridge RPC task failed: %s", exc)


class RelayClient:
    """dc-cloudflare-server WS bridge client → local FastMCP Streamable HTTP."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=None, write=None, pool=None)
        )
        self._assembler = ChunkAssembler()
        self._inflight: dict[str, asyncio.Task] = {}
        self._send_lock = asyncio.Lock()

    async def run(self) -> None:
        """Reconnect loop with exponential backoff until cancelled."""
        try:
            backoff = RECONNECT_BASE_S
            while True:
                started = time.monotonic()
                replaced = False
                try:
                    await self._serve()
                except asyncio.CancelledError:
                    raise
                except ConnectionClosed as exc:
                    if exc.rcvd and exc.rcvd.code == WS_CLOSE_REPLACED:
                        replaced = True
                        logger.error(
                            "Bridge connection replaced by another instance with the same "
                            "deviceId (%s); retrying in %.0fs",
                            _resolve_device_id(self._config),
                            REPLACED_BACKOFF_S,
                        )
                    else:
                        logger.warning("Bridge connection closed: %s", exc)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Bridge connection lost: %s", exc)

                if replaced:
                    delay = REPLACED_BACKOFF_S
                else:
                    if time.monotonic() - started > 60:
                        backoff = RECONNECT_BASE_S
                    delay = backoff
                    backoff = min(backoff * 2, RECONNECT_MAX_S)
                logger.info("Reconnecting in %.0fs …", delay)
                await asyncio.sleep(delay)
        finally:
            await self._http.aclose()

    async def _serve(self) -> None:
        url = _build_connect_url(self._config)
        # Use application-level text "ping"/"pong" so DeviceRelayDO stays hibernated
        async with websockets.connect(
            url,
            additional_headers=_build_connect_headers(self._config),
            ping_interval=None,
            max_size=MAX_ASSEMBLED_BYTES,
        ) as ws:
            logger.info(
                "Bridge connected: %s (deviceId=%s)",
                url,
                _resolve_device_id(self._config),
            )
            await self._send_hello(ws)

            pong_event = asyncio.Event()
            heartbeat_task = asyncio.create_task(self._heartbeat_loop(ws, pong_event))
            try:
                async for raw in ws:
                    text = (
                        raw.decode("utf-8", errors="replace")
                        if isinstance(raw, (bytes, bytearray))
                        else raw
                    )
                    if text == "pong":
                        pong_event.set()
                        continue
                    await self._dispatch(ws, text)
            finally:
                heartbeat_task.cancel()
                tasks = list(self._inflight.values())
                self._inflight.clear()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(heartbeat_task, *tasks, return_exceptions=True)

    async def _heartbeat_loop(self, ws: Any, pong_event: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL_S)
            pong_event.clear()
            async with self._send_lock:
                await ws.send("ping")
            try:
                await asyncio.wait_for(pong_event.wait(), timeout=PONG_TIMEOUT_S)
            except TimeoutError:
                logger.warning("Bridge pong timeout; closing socket to reconnect")
                await ws.close()
                return

    def _local_headers(self, client_id: str | None = None) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._config.relay_local_token:
            headers["X-MCP-Token"] = self._config.relay_local_token
        if client_id:
            headers["X-Client-ID"] = client_id
        return headers

    async def _fetch_hello_info(self) -> dict[str, Any]:
        """Probe local FastMCP ``initialize`` for serverInfo & capabilities."""
        fallback: dict[str, Any] = {
            "serverInfo": {"name": format_server_name(self._config.relay_name), "version": __version__},
            "capabilities": {"tools": {}},
        }
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {
                    "name": "ica-mcp-bridge",
                    "version": __version__,
                },
            },
        }
        try:
            resp = await self._http.post(
                self._config.relay_local_url,
                headers=self._local_headers(),
                json=payload,
                timeout=5.0,
            )
            if resp.status_code != 200:
                return fallback
            data = _parse_mcp_http_response(resp)
            result = data.get("result")
            if not isinstance(result, dict):
                return fallback
            info: dict[str, Any] = {
                "serverInfo": result.get("serverInfo") or fallback["serverInfo"],
                "capabilities": result.get("capabilities") or fallback["capabilities"],
            }
            if isinstance(result.get("instructions"), str) and result["instructions"]:
                info["instructions"] = result["instructions"]
            return info
        except Exception as exc:  # noqa: BLE001
            logger.debug("Local MCP initialize probe failed, using fallback: %s", exc)
            return fallback

    async def _send_hello(self, ws: Any) -> None:
        info = await self._fetch_hello_info()
        hello: dict[str, Any] = {
            "type": "hello",
            "deviceId": _resolve_device_id(self._config),
            "bridgeVersion": __version__,
            "serverInfo": info["serverInfo"],
            "capabilities": info["capabilities"],
        }
        if "instructions" in info:
            hello["instructions"] = info["instructions"]
        await self._send_wire(ws, hello)

    async def _dispatch(self, ws: Any, raw: str) -> None:
        try:
            msg = self._assembler.push_frame(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ignoring invalid bridge frame: %s", exc)
            return
        if msg is None:
            return

        mtype = msg.get("type")
        if mtype == "hello_ack":
            logger.info("Relay accepted hello (deviceId=%s)", msg.get("deviceId"))
        elif mtype == "otp_challenge":
            challenge_id = str(msg.get("challengeId") or "")
            logger.warning(
                "OAuth Local OTP [%s] for client %s (IP %s, expires %ss)",
                msg.get("otp"),
                msg.get("clientName") or msg.get("clientId"),
                msg.get("requesterIp"),
                msg.get("expiresInSec"),
            )
            await self._send_wire(
                ws,
                {
                    "type": "otp_ack",
                    "challengeId": challenge_id,
                    "displayedAt": int(time.time() * 1000),
                },
            )
        elif mtype == "rpc_cancel":
            req_id = msg.get("reqId")
            if isinstance(req_id, str):
                task = self._inflight.pop(req_id, None)
                if task is not None:
                    task.cancel()
            logger.warning(
                "RPC %s cancelled by relay: %s", req_id, msg.get("reason")
            )
        elif mtype == "rpc_request":
            req_id = msg.get("reqId")
            if not isinstance(req_id, str) or not req_id:
                logger.warning("Dropping rpc_request without valid reqId")
                return
            task = asyncio.create_task(self._handle_rpc_request(ws, msg))
            self._inflight[req_id] = task
            task.add_done_callback(lambda _t, rid=req_id: self._inflight.pop(rid, None))
            task.add_done_callback(_log_task_error)
        else:
            logger.debug("Ignoring unknown bridge message type: %s", mtype)

    async def _handle_rpc_request(self, ws: Any, msg: dict[str, Any]) -> None:
        req_id = str(msg["reqId"])
        method = msg.get("method")
        if not isinstance(method, str) or not method:
            await self._send_wire(
                ws,
                {
                    "type": "rpc_response",
                    "reqId": req_id,
                    "error": {"code": -32600, "message": "Invalid RPC method"},
                },
            )
            return

        meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {}
        client_id = meta.get("clientId") if isinstance(meta.get("clientId"), str) else None
        rpc_body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
        }
        if msg.get("params") is not None:
            rpc_body["params"] = msg["params"]

        try:
            resp = await self._http.post(
                self._config.relay_local_url,
                headers=self._local_headers(client_id=client_id),
                json=rpc_body,
            )
            if resp.status_code >= 400:
                await self._send_wire(
                    ws,
                    {
                        "type": "rpc_response",
                        "reqId": req_id,
                        "error": {
                            "code": RPC_ERR_LOCAL_MCP,
                            "message": f"Local MCP HTTP {resp.status_code}: {resp.text[:300]}",
                        },
                    },
                )
                return

            parsed = _parse_mcp_http_response(resp)
            if "error" in parsed and parsed["error"] is not None:
                await self._send_wire(
                    ws,
                    {
                        "type": "rpc_response",
                        "reqId": req_id,
                        "error": parsed["error"],
                    },
                )
            else:
                await self._send_wire(
                    ws,
                    {
                        "type": "rpc_response",
                        "reqId": req_id,
                        "result": parsed.get("result", {}),
                    },
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Bridge RPC %s (%s) failed: %s", req_id, method, exc)
            try:
                await self._send_wire(
                    ws,
                    {
                        "type": "rpc_response",
                        "reqId": req_id,
                        "error": {
                            "code": RPC_ERR_LOCAL_MCP,
                            "message": f"Local MCP error: {exc}",
                        },
                    },
                )
            except Exception as send_exc:  # noqa: BLE001
                logger.debug("WS closed while reporting RPC error: %s", send_exc)

    async def _send_wire(self, ws: Any, msg: dict[str, Any]) -> None:
        frames = encode_with_chunking(msg)
        async with self._send_lock:
            for frame in frames:
                await ws.send(frame)


async def run_relay_client(config: AppConfig) -> None:
    """Run the dc-cloudflare-server bridge client until cancelled."""
    await RelayClient(config).run()


def main() -> None:
    from mcp_tools.shared.logger import configure

    configure()
    parser = argparse.ArgumentParser(
        description="Bridge client: connect local FastMCP server to dc-cloudflare-server"
    )
    parser.add_argument("--config", help="path to mcp-server.config.json")
    args = parser.parse_args()

    config = load_config(args.config)
    if not config.relay_enabled:
        logger.info("relay disabled in config (relay_enabled=false) — nothing to do")
        return
    if not config.relay_worker_url:
        logger.error("relay_enabled=true but relay_worker_url is empty")
        sys.exit(1)

    try:
        asyncio.run(RelayClient(config).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
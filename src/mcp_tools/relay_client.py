"""Outbound relay client — expose the local FastMCP server over the public internet.

拓扑：

    Remote PC (Devin CLI / Copilot)
        │  MCP over HTTP + SSE（公网，Header X-TestPC 选择目标 Test PC）
        ▼
    Cloudflare Worker /mcp ── X-API-Key 鉴权
        │  WebSocket 隧道（本模块 <-> RelayDO）
        ▼
    Test PC 本模块 ── HTTP 转发 ──► 本地 FastMCP (relay_local_url)

Test PC 没有公网 IP，所以本模块**主动出站**连 Worker 的 /relay WebSocket，
握手时经 Header ``X-TestPC`` 上报本机身份（多台 Test PC 互不覆盖）；
Worker 把远程 MCP 客户端的 HTTP 请求整包经隧道转回来，本模块原样转发给
本地 FastMCP 服务并把响应（含 SSE 流）分块回传。Worker 不感知 MCP 协议，
工具列表由本地服务决定。

多客户端约定：Remote PC 用 ``X-TestPC`` 头选择目标 Test PC、用
``X-Client-ID`` 头声明身份（Worker 透传，Test PC 本地日志可见谁在操作）；
请求-响应由 HTTP 连接与隧道请求 id 天然配对，不串线。

运行方式：
    python -m mcp_tools.relay_client                 # 独立运行（读 config）
    python -m mcp_tools.relay_client --config X.json # 指定配置文件
server.py 在 config.relay_enabled 时也会后台启动本客户端。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import sys
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import websockets

from mcp_tools.config import AppConfig, load_config

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_S = 25.0  # WS 协议级 ping（NAT/防火墙空闲回收防护）
HEARTBEAT_TIMEOUT_S = 30.0
RECONNECT_BASE_S = 1.0
RECONNECT_MAX_S = 60.0
CHUNK_BYTES = 64 * 1024  # 单条 WS 消息上限（64KB），与 Worker 侧约定一致
MAX_WS_MESSAGE_BYTES = 16 * 1024 * 1024

# 回传响应时只保留这些头（会话与内容类型），其余丢弃
_RESPONSE_HEADERS = ("content-type", "mcp-session-id")


def _build_connect_headers(config: AppConfig) -> dict[str, str]:
    """WebSocket 握手头：Bearer 鉴权 + 本机身份（X-TestPC）。"""
    headers = {"Authorization": f"Bearer {config.relay_token}"}
    if config.relay_name:
        headers["X-TestPC"] = config.relay_name
    return headers


def _log_task_error(task: asyncio.Task) -> None:
    """Consume a finished handler task so its failure is logged, not dropped.

    Without retrieving the exception the event loop would emit
    "Task exception was never retrieved"; cancelled tasks are expected.
    """
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        logger.warning("Relay handler task failed: %s", exc)


def _build_target_url(base_url: str, raw_path: Any) -> str:
    """Combine *base_url* scheme/netloc with the forwarded *raw_path* + query."""
    if raw_path is None or raw_path == "":
        return base_url
    if not isinstance(raw_path, str):
        raise ValueError(f"Invalid relay path type: {type(raw_path).__name__}")
    req = urlsplit(raw_path)
    if req.scheme or req.netloc:
        raise ValueError(f"Invalid relay path: {raw_path!r}")
    base = urlsplit(base_url)
    path = req.path if req.path.startswith("/") else f"/{req.path}"
    return urlunsplit((base.scheme, base.netloc, path, req.query, ""))


class RelayClient:
    """WS 隧道客户端：收 http_request → 转发本地 FastMCP → 分块回传。"""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        # 本地转发不设读超时（工具调用可达 300s+），由 Worker 隧道超时兜底
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=None, write=None, pool=None)
        )

    async def run(self) -> None:
        """连接循环：断线指数退避重连，直到被取消。"""
        try:
            backoff = RECONNECT_BASE_S
            while True:
                started = time.monotonic()
                try:
                    await self._serve()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 连接级错误统一走重连
                    logger.warning("Relay connection lost: %s", exc)
                if time.monotonic() - started > 60:
                    backoff = RECONNECT_BASE_S  # 健康会话后重置退避
                logger.info("Reconnecting in %.0fs …", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, RECONNECT_MAX_S)
        finally:
            # 无论取消还是致命异常，本地转发客户端都必须关闭
            await self._http.aclose()

    async def _serve(self) -> None:
        url = self._config.relay_worker_url
        async with websockets.connect(
            url,
            additional_headers=_build_connect_headers(self._config),
            ping_interval=HEARTBEAT_INTERVAL_S,
            ping_timeout=HEARTBEAT_TIMEOUT_S,
            max_size=MAX_WS_MESSAGE_BYTES,
        ) as ws:
            logger.info("connected: %s", url)
            inflight: set[asyncio.Task] = set()
            try:
                async for raw in ws:
                    await self._dispatch(ws, raw, inflight)
            finally:
                # 断线：取消所有在途转发任务
                for task in inflight:
                    task.cancel()
                await asyncio.gather(*inflight, return_exceptions=True)

    async def _dispatch(self, ws, raw: str, inflight: set[asyncio.Task]) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Ignoring unparseable relay message")
            return
        if not isinstance(msg, dict):
            logger.warning("Ignoring non-object relay message")
            return
        mtype = msg.get("type")
        if mtype == "ping":
            await ws.send(json.dumps({"type": "pong"}))
        elif mtype == "pong":
            return
        elif mtype == "http_request":
            task = asyncio.create_task(self._handle_request(ws, msg))
            inflight.add(task)
            task.add_done_callback(inflight.discard)
            task.add_done_callback(_log_task_error)
        else:
            logger.warning("Ignoring unknown relay message type: %s", mtype)

    async def _handle_request(self, ws, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        try:
            method = msg.get("method") or "GET"
            target_url = _build_target_url(self._config.relay_local_url, msg.get("path"))
            headers = dict(msg.get("headers") or {})
            if self._config.relay_local_token:
                headers["x-mcp-token"] = self._config.relay_local_token
            body = base64.b64decode(msg.get("body") or "", validate=True)
        except Exception as exc:  # noqa: BLE001 - 字段解析失败统一回传 http_end
            if isinstance(req_id, str) and req_id:
                try:
                    await self._send(
                        ws, {"type": "http_end", "id": req_id, "error": str(exc)}
                    )
                except Exception as send_exc:  # noqa: BLE001 - WS 已断，由 _serve 统一重连
                    logger.debug("WS closed while reporting failure: %s", send_exc)
            else:
                logger.warning("Dropping relay request with invalid fields: %s", exc)
            return

        try:
            async with self._http.stream(
                method, target_url, headers=headers, content=body
            ) as resp:
                resp_headers = {
                    k: v for k, v in resp.headers.items() if k.lower() in _RESPONSE_HEADERS
                }
                await self._send(
                    ws,
                    {
                        "type": "http_response_start",
                        "id": req_id,
                        "status": resp.status_code,
                        "headers": resp_headers,
                    },
                )
                async for chunk in resp.aiter_bytes():
                    for i in range(0, len(chunk), CHUNK_BYTES):
                        piece = chunk[i : i + CHUNK_BYTES]
                        await self._send(
                            ws,
                            {
                                "type": "http_chunk",
                                "id": req_id,
                                "data": base64.b64encode(piece).decode("ascii"),
                            },
                        )
                await self._send(ws, {"type": "http_end", "id": req_id, "error": None})
        except Exception as exc:  # noqa: BLE001 - 任何失败都要向 Worker 回传 http_end
            logger.warning("Relay request %s failed: %s", req_id, exc)
            try:
                await self._send(ws, {"type": "http_end", "id": req_id, "error": str(exc)})
            except Exception as send_exc:  # noqa: BLE001 - WS 已断，由 _serve 统一重连
                logger.debug("WS closed while reporting failure: %s", send_exc)

    @staticmethod
    async def _send(ws, msg: dict[str, Any]) -> None:
        await ws.send(json.dumps(msg, separators=(",", ":")))


async def run_relay_client(config: AppConfig) -> None:
    """Run the relay client until cancelled (shared by server.py integration)."""
    await RelayClient(config).run()


def main() -> None:
    from mcp_tools.shared.logger import configure

    configure()
    parser = argparse.ArgumentParser(
        description="Relay client: tunnel local FastMCP server through a public Worker"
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
"""FastMCP HTTP client — calls MCP tools via HTTP for write operations."""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 120.0


class MCPClient:
    """Synchronous HTTP client for calling FastMCP tools."""

    def __init__(self, base_url: str = "http://localhost:3456") -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=_DEFAULT_TIMEOUT,
            follow_redirects=True,
        )

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Call an MCP tool by name with arguments.

        Uses the FastMCP streamable-http JSON-RPC endpoint.
        """
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }

        try:
            resp = self._client.post(
                "/mcp/",
                json=payload,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
            )
            resp.raise_for_status()

            # Handle both JSON and SSE responses.
            content_type = resp.headers.get("content-type", "")
            if "text/event-stream" in content_type:
                data = self._parse_sse(resp.text)
            else:
                data = resp.json()

            if "error" in data:
                raise RuntimeError(f"MCP tool error: {data['error']}")

            # Extract text content from result.
            result = data.get("result", {})
            content = result.get("content", [])
            if content and isinstance(content, list):
                texts = [c.get("text", "") for c in content if c.get("type") == "text"]
                return "\n".join(texts) if texts else result
            return result

        except httpx.HTTPStatusError as exc:
            logger.error("MCP HTTP error: %s %s", exc.response.status_code, exc.response.text[:200])
            raise RuntimeError(f"MCP server error: {exc.response.status_code}") from exc
        except httpx.ConnectError as exc:
            logger.error("MCP connection failed: %s", self.base_url)
            raise RuntimeError(f"Cannot connect to MCP server at {self.base_url}") from exc
        except Exception as exc:
            logger.error("MCP call failed: %s", exc)
            raise

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _parse_sse(text: str) -> dict:
        """Parse SSE response, extracting the last JSON data block."""
        import json
        data = {}
        for line in text.strip().split("\n"):
            if line.startswith("data: "):
                try:
                    data = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
        return data

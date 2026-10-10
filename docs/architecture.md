# 架构文档 — ICA MCP Tools

架构基线：拓扑、模块职责、数据流、设计契约。

- 权威：架构与模块职责；更新时机：相关变更时
- 测试体系见 [testing.md](./testing.md)；操作命令与硬约束见根目录 `AGENTS.md`

## 总览

This is a **FastMCP 3.x** server (`mcp-tool-collection`) providing a remote board control tool set:

```text
MCP 客户端 (Copilot / Claude 等)          bash 子代理 / 脚本
        │ streamable-http (tools/call)           │ python -m mcp_tools.mcp_board
        ▼                                         ▼
        └────────────► src/mcp_tools/server.py ◄─┘
                            │ 注册工具 + 发现插件
                            ▼
                 src/mcp_tools/tools/remote_board/
                    ├── ssh.py   (paramiko, asyncio.to_thread)
                    ├── serial.py (pyserial)
                    └── protocol.py (连接注册表 asyncio.Lock)
                            │
                            ▼
                     远程板卡 (SSH / 串口)
```

### Server startup sequence (`src/mcp_tools/server.py`)

1. Load config from `config/mcp-server.config.json` (or defaults)
2. Register built-in tool sets (`remote_board.register()`)
3. Discover user plugins from `extensions/` directory
4. Run with `stateless_http=True` transport

Shutdown 断开所有板卡连接（`disconnect_all_connections()`）。

### Remote Board (`src/mcp_tools/tools/remote_board/`)

- **Protocol-specific tools**: 10 MCP tools split by protocol — SSH (`ssh_connect/disconnect/execute/upload/download/relay_upload`) and Serial (`serial_connect/disconnect/send/read`). No unified `board_*` tools.
- **SSH** (`ssh.py`): `SSHConnection` via paramiko + `asyncio.to_thread`. `ssh_execute` returns output + exit code. File transfer via SFTP.
- **Serial** (`serial.py`): `SerialConnection` via pyserial. `serial_send` writes data only, `serial_read` reads buffer only — AI orchestrates send/read flow. No file transfer.
- **Connection registry**: Module-level `_connections` dict in `protocol.py` — keyed by `"{protocol}://{host}:{port}"`. All connections auto-disconnected on server shutdown.
- **Thread safety**: Each connection uses an `asyncio.Lock`; paramiko ops offloaded to `asyncio.to_thread`.

### CLI 客户端 (`src/mcp_tools/mcp_board.py`)

纯 HTTP 客户端，不实现板卡逻辑：解析命令行参数 → 向 `server.py` POST `tools/call`。服务只能执行 bash 的子代理/脚本/CI；调用方均为 MCP 客户端时可忽略。

### Configuration (`src/mcp_tools/config.py`)

Dataclass `AppConfig` loaded from JSON with defaults for all fields. Config file path resolved relative to CWD.

### Plugin system (`src/mcp_tools/plugin.py`)

Scans `extensions/` directory for subdirectories that export `register(mcp: FastMCP) -> None`. Failed plugins are skipped with `[SKIP]` log warning — other plugins and the server continue unaffected. Directory names must be valid Python identifiers.

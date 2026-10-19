# 架构文档 — ICA MCP Tools

架构基线：拓扑、模块职责、数据流、设计契约。

- 权威：架构与模块职责；更新时机：相关变更时
- 测试体系见 [testing.md](./testing.md)；操作命令与硬约束见根目录 `AGENTS.md`

## 总览

This is a **FastMCP 4.x** server (`mcp-tool-collection`) providing a remote board control tool set:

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
4. Serve `streamable-http` via `app.http_app()` + `uvicorn.run()`，每个 HTTP 请求经过 token 中间件

Shutdown 断开所有板卡连接（`disconnect_all_connections()`）。

### Token 鉴权（`TokenAuthMiddleware`）

- 纯 ASGI 中间件包装 `http_app()`，校验请求头 `X-MCP-Token`，与 `config.token` 用 `hmac.compare_digest` 比较。
- `config.token` 为空 = 不鉴权（仅调试）；失败返回 `401 {"error":"unauthorized"}`；lifespan scope 直接放行。
- CLI 客户端 `mcp_board.py` 通过环境变量 `MCP_TOKEN` 附带该头。

### 参数提示（`ParamHintsMiddleware`）

- FastMCP middleware（`server.py`，经 `app.add_middleware` 挂在 `tools/call` 链上）：校验类错误（拼错/未知参数、缺参）重抛时追加 `Available params for <tool> (* = required): port*, baudrate, capture_file`，agent 一次自纠；对插件注册的工具同样生效。非校验类错误原样透传。

### 日志策略

- access log 只记状态码 ≥ 400（`_ErrorOnlyAccessFilter`，成功请求不刷屏）；stateless 收尾的 `Terminating session: None` INFO 压为 WARNING（`shared/logger.py`）。其余启动/插件/连接 INFO 保留。

### Remote Board (`src/mcp_tools/tools/remote_board/`)

- **Protocol-specific tools**: 17 MCP tools — SSH 6 个（`ssh_connect/disconnect/execute/upload/download/relay_upload`）、Serial 7 个（`serial_connect/disconnect/status/send/expect_send/read/set_baud`）、`extensions/sc_board` 4 个（`tftp_control/tunnel_control/file_pull/file_get`）。No unified `board_*` tools。
- **SSH** (`ssh.py`): `SSHConnection` via paramiko + `asyncio.to_thread`. `ssh_execute` returns output + exit code. File transfer via SFTP.
- **Serial** (`serial.py`)：后台**读线程**持续把串口数据灌入有界 `_rx_buffer`（超限丢最老字节）并镜像写入 `capture_file` 全量落盘；后台**监控线程**每秒探测端口存在性，拔线即置 `connection_lost`。同步原语 `expect_one`（整行消费防膨胀、命中消费到匹配末尾）、`read_all`（取走即清）、`send_text`（`\xNN` 转义）、`expect_send`（pre→send→post 一次调用；**post 默认严格匹配**：发送前残留缓冲丢弃、命令回显行吸收，只认发送后新数据，`legacy_match=True` 回退旧行为，返回含 `ignored_stale_bytes`/`ignored_echo_bytes`/`matched_after_send`）、`set_baud`（pyserial 就地改速，capture 句柄不变）——工具层一律经 `asyncio.to_thread` 调用。`serial_send`/`serial_read` 保留，供显式两阶段流程使用（`send_data=""` 的纯等待调用保留全缓冲匹配语义）。
- **Connection registry**: Module-level `_connections` dict in `protocol.py` — keyed by connection id（serial `serial://{port}`、ssh `ssh://{host}:{port}`）。查找经 `find_connection()` 宽容解析：完整 id / 端口名（`COM20`）/ 参数省略（仅一个串口会话时），无法唯一确定时错误列出候选；`connection_lost` 的残骸在查找时清理，`serial_disconnect`/`ssh_disconnect` 成功后调用 `remove_connection`，`serial_connect` 对同端口旧会话先断再开（Windows 端口独占）。All connections auto-disconnected on server shutdown.
- **Thread safety**: Each connection uses an `asyncio.Lock`; paramiko ops offloaded to `asyncio.to_thread`。工具层 `serial_send`/`serial_expect_send`/`serial_read` 包 `async with conn._lock:`，并发 MCP 调用不会交错读写同一串口。

### CLI 客户端 (`src/mcp_tools/mcp_board.py`)

纯 HTTP 客户端，不实现板卡逻辑：解析命令行参数 → 向 `server.py` POST `tools/call`。服务只能执行 bash 的子代理/脚本/CI；调用方均为 MCP 客户端时可忽略。`MCP_URL` 默认 `http://127.0.0.1:3456/mcp`，`MCP_TOKEN` 环境变量携带鉴权头。

### GUI 控制台 (`src/mcp_tools/gui.py` + `run_gui.py`)

Tkinter 控制面板：顶部 tab bar（`帮助` 最左 + `控制台`；帮助页显示版本号/发布时间等，数据源 `mcp_tools.__init__` 的 `__version__`/`__release_date__`，见纯函数 `about_info()`）、编辑配置（`build_config` 校验后写回）、以子进程启停 MCP 服务并回显日志、状态面板（端口探测 + 经 MCP HTTP 查询 TFTP/隧道状态 + 本机串口列表）。`run_gui.py` 是打包入口：源码树跑 `pythonw run_gui.py`，frozen 时 `ica-mcp-gui.exe --serve` 直接跑服务端。GUI 只依赖纯函数（`build_config`/`parse_sse`/`probe_port` 等，见 `tests/test_gui.py`），不依赖 Tk 可测。

### Configuration (`src/mcp_tools/config.py`)

Dataclass `AppConfig` loaded from JSON with defaults for all fields. Config file path resolved relative to CWD（以 UTF-8-sig 读取，容忍 Windows 写入的 BOM）。

| 字段 | 默认值 | 用途 |
|------|--------|------|
| `port` / `plugin_scan_path` | 3456 / `./extensions/` | 原有 |
| `token` | `""` | HTTP 鉴权，空 = 关闭 |
| `work_dir` | `D:\ica-mcp` | 唯一交换目录（固件 + 日志，也是 TFTP 根） |
| `tftpd32_dir` | `D:\004.software\tftpd客户服务端` | `tftpd32.exe` + `Tftpd32.ini` 所在目录 |
| `server_host` / `server_user` | `<build-server-ip>` / `<username>` | `file_pull` 的 scp 源 |
| `serial_rx_max_mb` / `serial_default_baud` | 1 / 115200 | 串口接收缓冲上限、默认波特率 |
| `tunnel_forwards` | `[]` | 反向隧道转发表 `[{"local_port", "target_host", "target_port"}]` |
| `reconnect_interval_s` | 15 | 隧道看门狗检测间隔（秒） |

- `AppConfig.resolve_in_work_dir(name)`：把相对名解析到 `work_dir` 下、绝对名校验必须落在其中（大小写不敏感，防 `..` 穿越），越界抛 `ValueError`。
- `set_config()` / `get_config()`：服务启动时发布活动配置——工具与插件协议只拿到 `FastMCP` 实例，通过它读取配置。

### Plugin system (`src/mcp_tools/plugin.py`)

Scans `extensions/` directory for subdirectories that export `register(mcp: FastMCP) -> None`. Failed plugins are skipped with `[SKIP]` log warning — other plugins and the server continue unaffected. Directory names must be valid Python identifiers.

当前自带插件 `extensions/sc_board/`：`tftp_control`（起停 TFTPD32）、`tunnel_control`（SSH 反向隧道 `start/stop/status`，见 `tunnel.py` 的 `ReverseTunnel`：paramiko remote-forward，密码仅内存，看门狗自动重连，端口被占时明确报错）、`file_pull`（scp 拉固件到 `work_dir`）、`file_get`（读 `work_dir` 下日志回传 base64）；路径参数统一走 `resolve_in_work_dir` 校验。

### 打包与安装（`installer/ica-mcp-server.iss`）

唯一发布路线是 Inno Setup 安装包：捆绑 `runtime/python` 可移动 Python + 源码，入口 `run_gui.py`（pythonw 直接跑源码，非 frozen），安装后改写 config 的 `work_dir`/`tftpd32_dir` 指向安装目录，产物 `installer/Output/ica-mcp-server-setup-<version>.exe`。版本号三处必须同步：`pyproject.toml`、`src/mcp_tools/__init__.py` 的 `__version__`、`.iss` 的 `MyAppVersion`。（`config.load_config` 的 frozen `_MEIPASS` 分支与 `gui.base_dir()` 的 frozen 判断是 PyInstaller 路线的残留代码，当前链路不会命中，留作兼容未删。）

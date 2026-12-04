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

Shutdown 断开所有板卡连接（`disconnect_all_connections()`）并调用插件 `shutdown()` 清理托管子进程/套接字（内置 TFTP / `tftpd32.exe` / 反向隧道）。

### Token 与客户端标识（`TokenAuthMiddleware` / `ParamHintsMiddleware`）

- 纯 ASGI 中间件包装 `http_app()`，校验请求头 `X-MCP-Token`（与 `config.token` 用 `hmac.compare_digest` 比较，`config.token` 为空仅调试），同时提取 `X-Client-ID`（缺省 `anonymous`）注入请求上下文；lifespan scope 直接放行。
- FastMCP middleware（`ParamHintsMiddleware`）记录每次 `tools/call` 审计日志（写入 `shared/interaction_log.py`，敏感字段掩码 `***`），校验类错误重抛时追加 `Available params for <tool> (* = required): ...` 提示。
- CLI 客户端 `mcp_board.py` 通过 `MCP_TOKEN` / `MCP_TESTPC` / `MCP_CLIENT_ID` 环境变量附带请求头。

### 日志策略

- access log 只记状态码 ≥ 400（`_ErrorOnlyAccessFilter`，成功请求不刷屏）；stateless 收尾的 `Terminating session: None` INFO 压为 WARNING（`shared/logger.py`）。
- 统一连接交互与审计日志（`shared/interaction_log.py`）：每次服务实例启动时在 `staging_dir/logs/` 按实例 ID 生成唯一审计文件与逐连接归档文件（`<instance>_serial_COM3.log` / `<instance>_ssh_<host>_<port>.log`），单文件 50MB 轮转（保留 5 份）；串口显式 `capture_file` 继续维持纯原始字节镜像。

### Remote Board & Shared Discovery (`src/mcp_tools/tools/remote_board/` & `shared/network.py`)

- **Protocol-specific tools**: 30 MCP tools — 环境自发现 1 个（`host_status`）、宿主机只读 6 个（`host_list_directory/read_file/search_files/search_content/file_info/list_processes`，默认根目录为 `project_dir`，未配置时回落 `staging_dir`，受 `project_dir` + `staging_dir` + `readonly_allowed_dirs` 白名单约束）、SSH 10 个（`ssh_connect/disconnect/execute/upload/download/relay_upload` + 持久 PTY 会话 `ssh_shell_open/shell_exec/shell_send/shell_close`）、Serial 8 个（`serial_connect/disconnect/status/execute/send/expect_send/read/set_baud`）、`extensions/sc_board` 5 个（`tftp_control/poe_control/tunnel_control/file_pull/file_get`）。业务行为与设计取舍详见 [busy-logic.md](./busy-logic.md)。
- **Environment Discovery** (`shared/network.py` + `host_status` / `serial_status`): 串口探测只做操作系统枚举与 `_connections` 查表，绝不打开硬件串口（避免 DTR/RTS 复位）；网络探测列出活跃 IPv4 网卡并支持向 `target_host` 发起无发包 UDP 路由探测出站 `preferred_ip`。
- **SSH** (`ssh.py`): `SSHConnection` via paramiko + `asyncio.to_thread`。双模式执行：`execute()`（独立 `exec_command` 通道返回精确 `exit_code`）与持久交互 `invoke_shell()`（`shell_open/shell_exec/shell_send/shell_close`）；`upload/download` 支持运行期 SFTP 失败自动关闭 SFTP 并回退 SCP，工具层严格校验 `local_path` 位于 `staging_dir`；`ssh_execute`/传输遇到死连接时清理注册表。
- **Serial** (`serial.py`)：后台**读线程**与**监控线程**通过 `_io_lock` / `_capture_lock` 与同步调用互斥，并通过 `_rx_cond`（`threading.Condition`）事件驱动唤醒等待方；支持 `dtr`/`rts` 在 `open()` 前预置、可选 `reconnect_grace_s` 断线重枚举容忍、`serial_read` 静默合并窗口（`idle_timeout_s`）与非破坏性窥视（`peek=True`）、`expect_send` 多分支 `expect_any`（返回命中下标与模式）及 `pre`/`post` 双阶段超时保留尾部 ≤64KB 现场日志、`serial_execute` 发送前清残留 + 自定义 `prompt_pattern` + 可选 ANSI 剥离；所有阻塞工具通过 `_op_lock` + `_op_cancel` 防止协程取消后线程重入。
- **Connection registry**: Module-level `_connections` dict in `protocol.py`，`find_connection()` 支持完整 ID / 端口名 / 单会话省略；`ssh_connect` 与 `serial_connect` 重连前先同步断开旧会话。
- **Thread safety**: Each connection uses an `asyncio.Lock`（串口额外配 `_op_lock` / `_op_cancel` 防取消竞态与锁预算超时）。

### 公网中转（`src/mcp_tools/relay_client.py` + `dc-cloudflare-server`）

跨网访问：Remote PC 与 Test PC 不在同一局域网、双方均无公网 IPv4 时，通过内置的 `dc-cloudflare-server` 桥接协议经 Cloudflare Worker 暴露本服务。

```text
Remote AI Client (Gemini / Claude Code / Codex / MCP Inspector)
        │ MCP Streamable HTTP + OAuth 2.1（/d/<relay_name>/mcp）
        ▼
dc-cloudflare-server Worker ──► DeviceRelayDO ──WebSocket 隧道──► Test PC 出站连 /device/connect?deviceId=<relay_name>
        │ JSON-RPC 中继（900 KB 分片）                             │
        ▼                                                          ▼
        └────────────── rpc_response 回传 ◄─────────────── relay_client.py ──► 本地 FastMCP
```

- **网关侧（`dc-cloudflare-server`）**：负责 OAuth 2.1（DCR / CIMD / 静态客户端 + PKCE `S256` + 管理密码 + TOTP）、Streamable HTTP/SSE 封装以及按 `deviceId` 隔离的 `DeviceRelayDO`（多台 Test PC 独立路由，空闲纯文本 `"ping"`/`"pong"` 不唤醒 DO）。
- **隧道协议**（JSON over WS）：建连后上报 `hello{deviceId,bridgeVersion,serverInfo,capabilities}`；Worker→Test PC `rpc_request{reqId,method,params,meta}` / `rpc_cancel` / `otp_challenge`；Test PC→Worker `rpc_response{reqId,result|error}` / `otp_ack`；单帧超 900 KB 自动按 820 KB `chunk` 拆包与重组。
- **`relay_client.py`**：独立 asyncio 桥接客户端（`python -m mcp_tools.relay_client`），断线指数退避重连（1s→30s，被同 `deviceId` 实例顶替 `4001` 时退避 30s）；本地转发用 `httpx` POST JSON-RPC 到 `relay_local_url`（同时解析 JSON 与 SSE 响应，透传 `X-MCP-Token` 与 `X-Client-ID`）。`config.relay_enabled` 时 `server.py` lifespan 自动后台启动，随服务/GUI 一键启停。
- **配置**（`AppConfig`）：`relay_enabled` / `relay_worker_url`（`wss://<worker>/device/connect`）/ `relay_token`（设备 Token）/ `relay_name`（设备 ID，空 = `default`，多台 Test PC 每台唯一）/ `relay_local_url`（默认本机 `/mcp`）/ `relay_local_token`（本地服务鉴权，空=无）。

### CLI 客户端 (`src/mcp_tools/mcp_board.py`)

纯 HTTP 客户端，不实现板卡逻辑：解析命令行参数（`host-status`、`ssh`、`serial`、`sc` 全子命令）→ 向 `server.py` POST `tools/call`，兼容无空格 SSE `data:` 与多行事件解析，并在工具返回 `isError: true` 时以非 0 退出。

### GUI 控制台 (`src/mcp_tools/gui.py` + `run_gui.py`)

Tkinter 控制面板，分 `控制台` / `设置` / `帮助` 三个 tab：`控制台` 专注运行状态（服务/端口/TFTP/隧道/串口/PoE 开关摘要）、启停控制与深色实时日志/交互流视图（切换 `stdout`、`Agent 审计` 与各连接日志，显示最近操作方 `X-Client-ID`）；`设置` tab 按「基础服务与 TFTP / 串口与构建服务器 / PoE 交换机电源控制（含 1-4 口↔串口下拉/IP 映射）/ 公网桥接 (dc-cloudflare-server) 与反向隧道」4 组折叠滚动呈现（保存时自动联动回环 `relay_local_url` 端口与 `relay_local_token`）；Windows 用 `CREATE_NEW_PROCESS_GROUP` + `CTRL_BREAK_EVENT` 优雅停服，超时后 `kill()`；状态探测严格经主线程只读快照 `_runtime_snapshot` 隔离 `StringVar`。纯函数可不依赖 Tk 单测（见 `tests/test_gui.py`）。

### Configuration (`src/mcp_tools/config.py`)

Dataclass `AppConfig` loaded from JSON with defaults for all fields（以 UTF-8-sig 读取，容忍 Windows 写入的 BOM）。

| 字段 | 默认值 | 用途 |
|------|--------|------|
| `port` / `plugin_scan_path` | 3456 / `./extensions/` | 服务端口 / 插件目录 |
| `token` | `""` | HTTP 鉴权，空 = 关闭 |
| `project_dir` | `""` | 项目文件夹（可选）：宿主机只读工具默认根目录，自动加入只读白名单 |
| `staging_dir` | `D:\ica-mcp` | 唯一交换目录（固件 + 日志，也是 TFTP 根） |
| `tftpd32_dir` | `D:\ica-mcp\tftpd32` | `tftpd32.exe` + `Tftpd32.ini` 所在目录（随安装包同步，留空自动查找） |
| `server_host` / `server_port` / `server_user` / `server_key_path` | `""` / `22` / `""` / `""` | 构建机地址、端口、用户与可选私钥（`file_pull` / `tunnel` / `ssh_relay_upload` 默认源） |
| `serial_rx_max_mb` / `serial_default_baud` | 1 / 115200 | 串口接收缓冲上限、默认波特率 |
| `tftp_backend` / `tftp_port` | `"builtin"` / `69` | TFTP 后端开关（默认 `"builtin"` 纯 Python 内置 / `"tftpd32"` 外置）与监听端口 |
| `poe_enabled` / `poe_host` / `poe_user` / `poe_password` / `poe_ports` | `false` / `""` / `"root"` / `""` / `[]` | TP-LINK PoE 交换机开关、登录配置（明文由服务端 `securityEncode` 混淆）及 `1-4` 口↔串口/IP 映射 |
| `tunnel_forwards` | `[]` | 反向隧道转发表 `[{"local_port", "target_host", "target_port"}]` |
| `reconnect_interval_s` | 15 | 隧道看门狗检测间隔（秒） |

- `AppConfig.resolve_in_staging_dir(name)`：保留原始大小写返回解析路径，比较侧走 `normcase`（大小写不敏感，防 `..` 与跨盘符穿越），越界抛 `ValueError`。
- `set_config()` / `get_config()`：服务启动时发布活动配置——工具与插件协议只拿到 `FastMCP` 实例，通过它读取配置。

### Plugin system (`src/mcp_tools/plugin.py`)

Scans `extensions/` directory for subdirectories that export `register(mcp: FastMCP) -> None`（可选导出 `shutdown()` 随服务 `lifespan` 退出清理）。

当前自带插件 `extensions/sc_board/`：`tftp_control`（支持 `tftp_backend` 在纯 Python 内置 `BuiltinTFTPServer`/`py3tftp` 与 `tftpd32.exe` 间切换；前置校验 exe/ini、线程锁+无 BOM 系统 ANSI 写 ini、托管真实目录与 UDP 端口探测）、`poe_control`（TP-LINK TL-SG2206LP `1-4` 口上下电/重启与 `1-6` 口速率状态，支持按串口/IP 映射定位与串行防高频保护）、`tunnel_control`（SSH 反向隧道 `start/stop/status`，支持密码或 `server_key_path`）、`file_pull`（校验 `server_user` 后原子 `.part`+`os.replace` 拉取到 `staging_dir`）、`file_get`（支持 `offset` / `tail_bytes` / 截断 `reset` 标记读取 `staging_dir` 日志）。

### 打包与安装（`installer/ica-mcp-server.iss`）

唯一发布路线是 Inno Setup 安装包：捆绑 `runtime/python` 可移动 Python + 源码，入口 `run_gui.py`（pythonw 直接跑源码，非 frozen），安装后改写 config 的 `staging_dir`/`tftpd32_dir` 指向安装目录，产物 `installer/Output/ica-mcp-server-setup-<version>.exe`。版本号三处必须同步：`pyproject.toml`、`src/mcp_tools/__init__.py` 的 `__version__`、`.iss` 的 `MyAppVersion`。（`config.load_config` 的 frozen `_MEIPASS` 分支与 `gui.base_dir()` 的 frozen 判断是 PyInstaller 路线的残留代码，当前链路不会命中，留作兼容未删。）

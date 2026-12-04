# MCP Tools 使用文档

`ica-mcp-server` 对外暴露的全部 MCP 工具参考。服务端以 **streamable-http** 方式运行在 `0.0.0.0:3456`（端口可在配置文件中修改），MCP 客户端通过 HTTP 连接并调用以下工具。

## 目录

- [通用说明](#通用说明)
- [服务端与客户端配置](#服务端与客户端配置)
- [环境自发现（host_status）](#环境自发现host_status)
- [SSH 工具组（remote_board）](#ssh-工具组remote_board)
- [Serial 工具组（remote_board）](#serial-工具组remote_board)
- [sc_board 插件工具组](#sc_board-插件工具组)

## 通用说明

### 连接 ID（connection_id）

所有需要已建立连接的工具都通过 `connection_id` 引用连接，该 ID 由对应的 `*_connect` 工具返回。Serial 工具接受的写法很宽松：

| 写法 | 示例 | 说明 |
|------|------|------|
| 完整 ID | `serial://COM3` | `serial_connect` 返回的形式 |
| 端口名 | `COM3` | 等价于完整 ID（大小写不敏感） |
| 省略 | — | 只有一个串口会话时可直接省略该参数 |

| 协议 | connection_id 格式 | 示例 |
|------|-------------------|------|
| SSH | `ssh://{host}:{port}` | `ssh://192.168.1.100:22` |
| Serial | `serial://{port}` | `serial://COM3` |

连接由服务端进程统一管理，多次 MCP 调用可复用同一连接。连接不存在或已断开时，工具会返回错误；无法唯一确定连接时，错误信息会列出当前所有候选连接，按候选值重试即可。

### 文件交换目录（staging_dir）

所有文件类工具（`ssh_upload` 的本地路径、`capture_file`、`tftp_control` 的 `directory`、`file_pull` 的输出、`file_get` 的读取范围）都限定在配置的 `staging_dir` 之内，防止误操作服务器文件系统。默认为安装目录下的 `files`（Windows 安装包为 `D:\ica-mcp\files`）。

### 路径约定

- "本地" = MCP server 所在主机（运行本服务的机器）。
- `ssh_upload` / `ssh_download` 中的本地路径、串口 `capture_file` 均指 server 主机路径。

### 鉴权

配置 `token` 非空时，局域网直连客户端需携带 `X-MCP-Token`；留空则不鉴权。公网桥接走 `dc-cloudflare-server` 的 OAuth 2.1 门禁，见[服务端与客户端配置](#服务端与客户端配置)。

### 参数名拼错时

传了未知参数或拼错参数名时，错误信息末尾会附上该工具的完整参数表（`Available params for <tool> (* = required): port*, baudrate, capture_file`），照表一次重试即可，无需回查文档。

---

## 服务端与客户端配置

服务端固定使用 **streamable-http** 传输（`stateless_http=true`），MCP 端点路径为 **`/mcp`**，监听 `0.0.0.0:<port>`（默认 3456）。客户端只需拿到「怎么连 + 怎么鉴权」，工具列表由服务端决定，客户端无需随工具集变化改动。

### 服务端侧

**1. 配置文件** `config/mcp-server.config.json`（字段全表见 [usage.md §3](usage.md)）：

```json
{
  "port": 3456,
  "plugin_scan_path": "./extensions/",
  "token": "",
  "staging_dir": "D:\\ica-mcp"
}
```

只有这几项与「客户端能否连上」相关：

| 字段 | 作用 |
|------|------|
| `port` | 监听端口，客户端 URL 里的 `:<port>` 必须与之一致 |
| `token` | 非空时**所有** HTTP 请求必须带 `X-MCP-Token: <token>`，否则 401；空 = 不鉴权（仅调试用） |
| `plugin_scan_path` | 插件目录，决定 `sc_board` 那组工具是否出现 |

> 其余字段（`staging_dir`/`tftpd32_dir`/`tunnel_forwards` 等）只影响工具行为，不影响连接。

**2. 启动**（单实例：一台电脑只跑一个服务）：

```powershell
.\winvenv\Scripts\python -m mcp_tools.server
```

端口已被占用会直接退出报「端口已被占用」。也可用 GUI「启动服务」。

**3. 自检**（确认服务活着、鉴权头正确）：

```bash
curl -sS -N --ssl-no-revoke -X POST "http://127.0.0.1:3456/mcp" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

返回 SSE 的 `event: message` + `data: {"jsonrpc":"2.0",...}` 即正常；`token` 非空时补 `-H "X-MCP-Token: <token>"`。

### 客户端侧

URL 规则：`http://<服务端地址>:<port>/mcp`。**局域网**填服务端内网 IP；**跨网**走公网中继（见文末「公网中继」）。`token` 非空时必须在请求头带 `X-MCP-Token`。

**Claude Code**（`~/.claude/settings.json` 或项目 `.claude/settings.json`）：

```json
{
  "mcpServers": {
    "personal-tools": {
      "type": "url",
      "url": "http://192.168.1.10:3456/mcp",
      "headers": { "X-MCP-Token": "<token>" }
    }
  }
}
```

**通用 `mcpServers` JSON**（Claude Desktop / Cursor / Copilot 等）：

```json
{
  "mcpServers": {
    "ica-mcp": {
      "type": "http",
      "url": "http://192.168.1.10:3456/mcp",
      "headers": { "X-MCP-Token": "<token>" }
    }
  }
}
```

`token` 为空时删掉 `headers` 整行即可。

**Devin CLI**：

```bash
devin mcp add ica-mcp http://192.168.1.10:3456/mcp -H "X-MCP-Token: <token>"
```

### 公网中继（跨网访问）

Remote PC 与 Test PC 不同网、都没有公网 IP 时，通过内置的 `dc-cloudflare-server` 桥接协议主动出站连 Cloudflare Worker（无需端口映射，也无需额外安装 Node Bridge）。

**Test PC 侧**配置（本机 `config/mcp-server.config.json`，真实 token 不写入入库的 demo 文件）：

```json
{
  "relay_enabled": true,
  "relay_worker_url": "wss://dc.monci.top/device/connect",
  "relay_token": "<与 /admin 后台或 Worker DEVICE_TOKENS_JSON[relay_name] / DEVICE_TOKEN 一致>",
  "relay_name": "a003721",
  "relay_local_url": "http://127.0.0.1:3456/mcp",
  "relay_local_token": ""
}
```

- `relay_name`（GUI 显示为 **设备 ID `deviceId`**，兼容 JSON 别名 `device_id`）：作为 `?deviceId=<relay_name>` 上报给 Worker，同时决定客户端显示的 MCP 服务名 **`Ica-mcp-<deviceId>`**（如 `a003721` 显示为 `Ica-mcp-a003721`，留空为 `Ica-mcp-default`）。`relay_worker_url` / `relay_token` 亦兼容 JSON 别名 `worker_ws_url` / `device_token`。
- `relay_local_token`：本地服务 `token` 非空时填同一个值，空则留空（在 GUI 中保存配置时会自动与本地 `port`/`token` 联动同步）。
- `relay_enabled: true` 时 `python -m mcp_tools.server`（或 GUI 一键启动）会自动在后台连接；也可独立运行 `python -m mcp_tools.relay_client`。日志出现 `Bridge connected: wss://…/device/connect?deviceId=…` 即接入成功。

**公网链接推导规则**（GUI「帮助」页也会按当前设置实时自动推导并支持一键复制）：

1. 取 `relay_worker_url`（例如 `wss://dc.monci.top/device/connect`），将 `wss://` 换成 `https://` 并去掉路径，得到根域名 `<origin>`（如 `https://dc.monci.top`）。
2. **`relay_name`（GUI 显示 `设备 ID deviceId`）留空或为 `default`**：MCP URL 为 `<origin>/mcp`，服务显示名为 `Ica-mcp-default`。
3. **`relay_name` 填写了具体名称（如 `a003721`）**：MCP URL 为 `<origin>/d/<relay_name>/mcp`（即 `https://dc.monci.top/d/a003721/mcp`），服务显示名为 `Ica-mcp-a003721`。
4. **健康检查 URL**：`<origin>/health?deviceId=<relay_name>`（返回 `"bridgeOnline": true` 即该 Test PC 已在线）。
5. **设备与 Token 管理后台**：`<origin>/admin`（使用 Worker 管理密码 + 手机 2FA 动态码登录，可直接在网页中新增/重置/删除设备 `relay_token`、查看在线设备或吊销 OAuth 授权，无需手动编辑 Cloudflare Secrets）。

**Remote PC 侧**客户端（支持 MCP Streamable HTTP + OAuth 2.1，如 Gemini / Claude Code / Codex / MCP Inspector）：

- **Transport（传输方式）**：`Streamable HTTP`
- **MCP Server URL**：填按上述规则推导出的公网地址（如 `https://dc.monci.top/d/a003721/mcp`）。
- **自动发现客户端**（Gemini Spark / Claude / MCP Inspector / Gemini CLI）：只需填 MCP Server URL，Worker 已支持 RFC 9728（含按 `/d/<relay_name>/mcp` 路径返回受保护资源元数据）、RFC 8414、DCR 与 CIMD 自动发现。
  - Gemini CLI（`~/.gemini/settings.json`）示例：
    ```json
    {
      "mcpServers": {
        "ica-a003721": {
          "httpUrl": "https://dc.monci.top/d/a003721/mcp",
          "oauth": { "enabled": true }
        }
      }
    }
    ```
- **需要手动填写 OAuth 参数的平台**（如部分 Gemini Enterprise / Connected Apps）：
  - `Authorization URL`：`<origin>/authorize`（如 `https://dc.monci.top/authorize`）
  - `Token URL`：`<origin>/token`（如 `https://dc.monci.top/token`）
  - `Scope`：`mcp:tools offline_access`
  - `Client ID` / `Client Secret`：填写 Worker `STATIC_CLIENTS_JSON` 预置的静态客户端凭据（默认 `client_id` 为 `gemini-web`，回调地址 `https://vertexaisearch.cloud.google.com/oauth-redirect`）
- **浏览器授权登录**：首次连接触发 OAuth 2.1 授权页，输入 Worker 配置的管理密码（若 `AUTH_OTP_MODE` 启用 TOTP 则一并输入 6 位动态码）即可；桥接层会自动把 OAuth `clientId` 写入本地 `X-Client-ID` 供日志审计。

### 鉴权速查

| 场景 | 端点 | 鉴权方式 | 值的来源 |
|------|------|----------|----------|
| 局域网直连 | `http://<host>:3456/mcp` | `X-MCP-Token`（`token` 非空时） | 本机 config 的 `token` |
| 公网访问（Remote PC → Worker） | `https://dc.monci.top/d/<relay_name>/mcp` | OAuth 2.1（PKCE `S256` + 管理密码 + TOTP） | Worker secrets `ADMIN_PASSWORD_HASH` / `TOTP_SECRET` |
| 设备桥接（Test PC → Worker） | `wss://dc.monci.top/device/connect?deviceId=<relay_name>` | `Authorization: Bearer <relay_token>` | `/admin` 后台颁发的设备 Token，或 Worker secret `DEVICE_TOKENS_JSON` / `DEVICE_TOKEN` |

### 连接错误定位

| 现象 | 原因 | 处理 |
|------|------|------|
| `401 Unauthorized`（公网 `/mcp` 或 `/d/<id>/mcp`） | 未完成 OAuth 授权或 Access Token 已过期/被吊销 | 在客户端重新触发 OAuth 登录授权 |
| Bridge 日志报 `401` 连不上 `/device/connect` | `relay_token` 与 `/admin` 后台或 Worker `DEVICE_TOKENS_JSON[relay_name]` / `DEVICE_TOKEN` 不一致 | 在 `<origin>/admin` 核对/重置设备 Token 并同步更新本机 `relay_token` |
| 工具调用返回 `-32001`（Bridge offline） | 对应 `deviceId` 的 Test PC 未连上 Worker，或 `relay_name` 拼写不一致 | 查 `https://dc.monci.top/health?deviceId=<relay_name>`，确认 `bridgeOnline: true` |
| `{"error":"unauthorized"}`（局域网） | 未带或带错 `X-MCP-Token`，而 config 的 `token` 非空 | 客户端头与 config `token` 保持一致 |
| 连上但工具不全 | 插件未加载（如 `sc_board` 那 5 个工具） | 检查 `plugin_scan_path` 与启动日志的 plugin registered 行 |
---

## 环境自发现（host_status）

### host_status

一次性发现当前 Test PC 的串口列表、活跃会话、本机可用 IPv4 网卡、`project_dir` 及 `staging_dir`（**绝不打开任何串口硬件**，零 DTR/RTS 复位风险）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `target_host` | str | `""` | 可选：目标板卡 IP 或主机名；传入时通过 UDP 路由探测出站 `preferred_ip`（U-Boot `serverip` 参考） |

**返回**：`{"serial_ports": [...], "connections": [...], "network": {"interfaces": [...], "preferred_ip": str | null}, "project_dir": str, "staging_dir": str, "poe": {"enabled": bool, ...}}`（当配置 `poe_enabled=true` 时，`poe.ports` 返回 `1-4` 口与板卡串口/IP 映射，对应 `serial_ports` 条目附带 `poe_port`/`board_ip`；目标不可达时 `preferred_ip` 为 `null` 并附 `probe_error`，调用本身不报错）。

---

## SSH 工具组（remote_board）

针对目标板卡（通常是 ARM 开发板）的 SSH 远程控制。

### ssh_connect

建立到目标板卡的 SSH 连接。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `host` | str | 必填 | 目标主机 IP 或域名 |
| `port` | int | `22` | SSH 端口 |
| `username` | str | `""` | 登录用户名 |
| `password` | str | `""` | 登录密码（无密码设备如 OpenWrt/Dropbear 默认 `root` 直接留空，自动按 `none` → 空密码 → `keyboard-interactive` 认证） |
| `private_key` | str | `""` | 可选：server 主机上的 SSH 私钥文件路径 |
| `timeout` | float | `30.0` | 连接超时（秒） |

**返回**：`"Connected: ssh://{host}:{port}"`（同地址重连会自动先断开旧会话）。

### ssh_disconnect

断开并关闭指定 SSH 连接。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | `ssh_connect` 返回的连接 ID |

**返回**：`"Disconnected: {connection_id}"`

### ssh_execute

在远程主机上执行一条 **单次隔离** shell 命令（`exec_command`）并等待完成。最适合依赖精确 `exit_code` 与 `[stderr]` 隔离的自动化断言。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 必填 | 活动 SSH 连接 ID |
| `command` | str | 必填 | 要执行的 shell 命令 |
| `timeout_s` | float | `30.0` | 命令超时（秒） |

**返回**：包含 `stdout`、`stderr`、`exit_code` 的结果；若连接已断开会自动清理注册表并报错。

### ssh_shell_open / ssh_shell_exec / ssh_shell_send / ssh_shell_close

基于 `invoke_shell()` 的**持久化交互 PTY 会话**，在关闭前连续保持 `cd` 工作目录、环境变量 `export` 与交互式上下文：

- **`ssh_shell_open(connection_id, term="vt100", width=160, height=48, wait_s=1.0)`**：开启持久交互 Shell（重复调用幂等）并返回初始提示/Banner。
- **`ssh_shell_exec(connection_id, command, prompt_pattern="", timeout_s=30.0)`**：在持久 Shell 中执行命令。默认通过内置完成哨兵识别命令结束并提取精确 `exit_code`；交互式子菜单/CLI 可传 `prompt_pattern`（如 `"=>"` / `"re:..."`）。
- **`ssh_shell_send(connection_id, data="", read_timeout_s=0.5)`**：发送原始按键/控制符（如 `"\x03"` 发 Ctrl+C）或交互应答并读取回显。
- **`ssh_shell_close(connection_id)`**：关闭 PTY Shell 通道。

### ssh_upload

从 MCP server 主机 `staging_dir` 内上传文件到远程主机（优先 SFTP，运行期 SFTP 异常自动回退 SCP）。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 活动 SSH 连接 ID |
| `local_path` | str | server 主机 `staging_dir` 内的源文件路径（相对路径按 `staging_dir` 解析，拒绝越界） |
| `remote_path` | str | 远程主机上的目标路径 |

**返回**：成功/失败信息。

### ssh_download

从远程主机下载文件到 MCP server 主机 `staging_dir` 内的指定精确路径（优先 SFTP，运行期 SFTP 异常自动回退 SCP；自动创建缺失父目录）。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 活动 SSH 连接 ID |
| `remote_path` | str | 远程主机上的源文件路径 |
| `local_path` | str | server 主机 `staging_dir` 内的精确目标路径（拒绝越界） |

**返回**：成功/失败信息。

### ssh_relay_upload

中转上传：从**另一台 Ubuntu 主机**取文件，经 MCP server 中转后写入 SSH 目标机。典型场景：构建服务器产出 → 板卡。

流程：Ubuntu 拉到 server 临时目录 → 上传到目标 → **删除临时副本**。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 必填 | 目标板卡的 SSH 连接 ID |
| `source_path` | str | 必填 | 源文件在 Ubuntu 上的路径 |
| `remote_path` | str | 必填 | 目标板卡上的路径 |
| `source_host` | str | `""` | 源 Ubuntu 主机地址（空则回退 `config.server_host`） |
| `source_username` | str | `""` | 源主机用户名（空则回退 `config.server_user`） |
| `source_password` | str | `""` | 源主机密码（空且配置了 `server_key_path` 时尝试私钥） |
| `source_port` | int | `0` | 源主机 SSH 端口（0 则回退 `config.server_port`，默认 22） |
| `timeout_s` | float | `60.0` | 超时（秒） |

**返回**：`{"size", "md5", "sha256", ...}` 校验信息（与 file_pull 一致的风格）。

---

## Serial 工具组（remote_board）

通过串口与板卡交互，是 U-Boot / 内核刷机脚本的核心原语。

### serial_status

查询单个串口状态（仅查操作系统枚举与服务端活跃连接注册表，**绝不打开串口硬件**，零 DTR/RTS 复位风险）。

| 参数 | 类型 | 说明 |
|------|------|------|
| `port` | str | 串口名，如 `COM3` 或 `/dev/ttyUSB0` |

**返回**：`{"port", "exists", "in_use", "connected", "connection_id", "reconnecting", "baudrate", "description", "hwid", "error"}`

### serial_connect

打开串口连接，后台线程持续读取数据。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `port` | str | 必填 | 串口名 |
| `baudrate` | int | `0` | 波特率；`0` 表示使用配置的默认值（默认 115200） |
| `capture_file` | str | `""` | 可选：将全部接收数据落盘到 staging_dir 内的文件。**追加模式**：重连时传同一路径即续写同一条时间线 |
| `line_ending` | str | `"\n"` | 连接级默认终止符：`\n` / `\r`（CR-only 控制台，多数 U-Boot 需此值）/ `\r\n`；也接受字面写法 `"\\r"`。`serial_execute` 自动追加此值，`serial_expect_send` 可传 `append_line_ending=true` 启用。**接收数据始终归一为 `\n`** |
| `dtr` | bool \| null | `null` | 打开串口前预置 DTR 电平（先设后 `open()`），`null` 保持驱动默认 |
| `rts` | bool \| null | `null` | 打开串口前预置 RTS 电平（先设后 `open()`），`null` 保持驱动默认 |
| `reconnect_grace_s` | float | `0.0` | 板卡硬重启引发 USB-UART 短暂重枚举时的自动重连宽限期（秒）；`0` = 立即报断开 |
| `prompt_pattern` | str | `""` | 可选：`serial_execute` 使用的提示符正则（或 `re:<expr>`）；空 = 默认 `.*[#$>]\s*$` |

**返回**：`"Connected: serial://{port}"`。同一端口重复 connect 会自动先断开旧会话（Windows 端口独占）。重连未传 `capture_file` 时返回中附带警告（采集已停止）；仅换波特率请用 [`serial_set_baud`](#serial_set_baud)，不要断开重连。

### serial_disconnect

关闭串口连接。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 可省略：完整 ID / 端口名（`COM3`）/ 单会话时留空，见[连接 ID](#连接-idconnection_id) |

**返回**：`"Disconnected: {connection_id}"`

### serial_execute

在稳定提示符状态下发送命令并等待提示符返回：发送前自动清空残留 RX 缓冲防旧提示符误命中，追加连接级 `line_ending`，并剥离命令回显、ANSI 颜色转义码（默认）与结尾提示符。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 可省略 | 见[连接 ID](#连接-idconnection_id) |
| `command` | str | 必填 | 要执行的命令（无需自带结尾换行） |
| `timeout_s` | float | `30.0` | 超时（秒） |
| `prompt_pattern` | str | `""` | 可选：本次覆盖连接级 `prompt_pattern`（正则或 `re:<expr>`） |
| `strip_ansi` | bool | `true` | 是否在匹配提示符与返回 `output` 时剥离 ANSI 转义序列 |

**返回**：`{"output": str, "timed_out": bool, "duration_ms": float}`

### serial_send

向串口写入数据，不等待响应（响应用 `serial_read` 读取）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 可省略 | 见[连接 ID](#连接-idconnection_id) |
| `data` | str | `""` | 要写入的文本；支持 `\xNN` 转义，如 `"\x03"` 发送 Ctrl+C |
| `timeout_s` | float \| null | `null` | 可选：等锁与串口写超时上限（秒）；`null` 沿用连接默认（30s） |

> ⚠️ **不会自动追加换行**：`data` 按原样写出，`serial_connect` 的 `line_ending` 在此不生效。要让设备执行命令，须自己带行尾，如 `"data": "ls\r"`。U-Boot 多数只认 CR（`\r`），不认 LF。

**返回**：`"Sent {n} bytes"`

### serial_expect_send

**"等待提示符 → 发送 → 等待响应"三步合一**，刷机脚本的基本操作单元。支持单模式或列表多分支 `expect_any`（最早命中胜出），`pre_pattern` 超时或 `post_pattern` 匹配/超时阶段均收集过程日志（上限 64 KB 尾部保留）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 可省略 | 见[连接 ID](#连接-idconnection_id) |
| `pre_pattern` | str \| list[str] | `""` | 发送前等待的文本（或 `re:<正则>`，支持列表多分支 `expect_any`，最早命中胜出）；空 = 立即发送；超时跳过发送并返回等待期 `output` |
| `send_data` | str | `""` | 要写入的数据；支持 `\xNN` 转义；空 = 只等待 |
| `post_pattern` | str \| list[str] | `""` | 发送后等待的文本（或 `re:<正则>`，支持列表多分支 `expect_any`，如 `["U-Boot>", "login:", "re:root@.*#", "Kernel panic"]`）；空 = 不等待 |
| `timeout_s` | float | `10.0` | 每个等待阶段各自的超时（秒） |
| `legacy_match` | bool | `false` | `true` 恢复旧行为（可命中发送前残留与命令回显），一般不需要 |
| `append_line_ending` | bool | `false` | `true` 且 `send_data` 非空、未以 CR/LF 结尾时自动追加连接级 `line_ending`；按键输入请保持 `false` |

**换行说明**：`append_line_ending` 默认为 `false` 以保护 `" "` 等按键输入；发普通命令时可自行在 `send_data` 拼 `\r`，或传 `"append_line_ending": true`。

**严格 post 匹配**（默认）：`post_pattern` 只在**发送之后**到达的数据中匹配——发送前的残留缓冲被丢弃（计数见 `ignored_stale_bytes`），命令回显行（含带前导空格或 `=> cmd` 前缀的回显）被吸收（计数见 `ignored_echo_bytes`）。因此 `post_matched: true` 真正表示"设备在你的命令之后产生了该 pattern"。

**返回**：`{"pre_matched", "post_matched", "matched_text", "matched_index", "pre_matched_text", "pre_matched_index", "pre_matched_pattern", "post_matched_text", "post_matched_index", "post_matched_pattern", "output", "output_truncated", "timed_out", "ignored_stale_bytes", "ignored_echo_bytes", "matched_after_send"}`
- `output` 包含等待期的过程输出（`pre_pattern` 超时或 `post_pattern` 匹配/超时均返回），最多保留尾部 64 KB（超限时 `output_truncated=true`）；
- 多分支匹配时，`pre_matched_index` / `post_matched_index`（及 `matched_index`）返回命中分支在列表中的下标，`*_matched_pattern` 返回命中的原始模式字符串；
- `matched_after_send` 为 `true` 才表示 post 匹配命中的是发送后的新数据。

**示例**（等 U-Boot 提示符后按任意键进入；`send_data` 是单个空格，按键输入不带行尾）：

```json
{
  "connection_id": "serial://COM3",
  "pre_pattern": "Hit any key to stop autoboot",
  "send_data": " ",
  "post_pattern": "=>",
  "timeout_s": 10.0
}
```

### serial_read

读取设备迄今发出的全部数据；默认取走并清空缓冲区，也支持非破坏性窥视（`peek=true`）与静默合并窗口（`idle_timeout_s`）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 可省略 | 见[连接 ID](#连接-idconnection_id) |
| `timeout_s` | float | `5.0` | 总超时上限（秒，包含等锁与等新数据；串口一直被占用时及时报 `busy`） |
| `idle_timeout_s` | float | `0.05` | 收到首批字节后的静默合并窗口（秒），避免单行日志被拆成碎块；`0` = 立即返回 |
| `peek` | bool | `false` | `true` 时仅查看缓冲区而不清空，方便先判断板卡当前状态再调用 `serial_expect_send` |

**返回**：UTF-8 解码后的文本；无数据返回 `"(no data)"`。

### serial_set_baud

在不重连的情况下修改打开会话的波特率（pyserial 就地重配置串口）。只换速率时的推荐方式：`capture_file` 句柄不变、采集时间线零断档、`connection_id` 保持有效。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 可省略：见[连接 ID](#连接-idconnection_id) |
| `baudrate` | int | 必填：新的波特率（正整数，如 `921600`） |

**返回**：`"Baudrate set: {baudrate}"`

---

## sc_board 插件工具组

sc_board 是通过插件系统动态加载的扩展工具集（位于 `extensions/sc_board`），面向特定构建/测试流程。

### tftp_control

启动 / 停止 / 查询 TFTP 服务（双轨切换：默认 `config.tftp_backend = "builtin"` 使用纯 Python 内置 TFTP，零外部依赖；可选 `"tftpd32"` 使用外置 `tftpd32.exe`；监听端口由 `config.tftp_port` 指定，默认 `69`）。刷机时给板卡提供固件下载源。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `action` | str | 必填 | `start` / `stop` / `status` |
| `directory` | str | `""` | TFTP 根目录（仅 start 有效）；限 `staging_dir` 内；空 = 使用配置的 `staging_dir` |

**返回**：`{"running": bool, "backend": "builtin" | "tftpd32", "port": int, "tftp_dir": str, "port_69_bound": bool | null, "owned_by_server": bool, "local_ips": [...]}`（`local_ips` 于 `start` 时返回）。

### tunnel_control

管理到构建服务器的反向 SSH 隧道（支持密码或配置的 `server_key_path` 私钥；密码仅存内存、不落盘）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `action` | str | 必填 | `start` / `stop` / `status` |
| `password` | str | `""` | 构建服务器密码（start 且未配 `server_key_path` 时必填） |

start 前提：配置中 `tunnel_forwards` 非空（定义端口转发规则）。

**返回**：`{"transport_active": bool, "forwards": [...], "reconnect_count": int}`

### file_pull

从构建服务器拉取产物文件到本地 staging_dir（经由隧道/直连 SCP）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `source_path` | str | 必填 | 构建服务器上的文件路径 |
| `password` | str | `""` | 构建服务器密码（未配 `server_key_path` 时必填） |
| `local_name` | str | `""` | 本地保存文件名（staging_dir 内）；空 = 保留原文件名 |

**返回**：`{"size", "md5", "sha256", "local_path"}`

### file_get

读取 `staging_dir` 内的文件内容，以 base64 返回（适合二进制/固件传输与偏移续读；读 UTF-8 文本日志或代码优先使用 `host_read_file`）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `filename` | str | 必填 | staging_dir 内的文件名 |
| `max_bytes` | int | `67108864`（64MB） | 单次最大读取字节数 |
| `offset` | int | `0` | 起始偏移（>=0，若超出文件当前长度则重置为 0 且 `reset=true`；与 `tail_bytes` 互斥） |
| `tail_bytes` | int | `0` | 仅读取文件末尾至多该字节数（与 `offset` 互斥） |

**返回**：`{"content_b64": str, "size": int, "total_size": int, "offset": int, "next_offset": int, "truncated": bool, "reset": bool}`

### poe_control

控制与查询 TP-LINK TL-SG2206LP 交换机板卡上下电（需在 config 配置 `poe_enabled: true`、`poe_host`、`poe_user`、`poe_password` 与 `poe_ports` 映射；仅 1–4 口支持 PoE 上电/下电/重启，5–6 口为上联 uplink 仅支持链路与速率读取）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `action` | str | 必填 | `status` / `on` / `off` / `cycle` / `linkrate` |
| `ports` | list[int] \| str \| int | `null` | 指定交换机端口（仅 1–4，如 `[1, 2]`、`"1,2"` 或 `1`） |
| `serial` | str | `""` | 按配置 `poe_ports` 中的串口号定位目标口（如 `"COM3"`） |
| `ip` | str | `""` | 按配置 `poe_ports` 中的板卡 IP 定位目标口（如 `"192.168.1.10"`） |

**返回**：包含 `ports`（每口角色 `poe`/`uplink`、映射串口/IP、供电/链路/实时收发 Mbps）与 `mappings`；`status` 另含 `global_power`。注意：交换机管理 CPU 较弱，工具内部已串行加锁与防高频间隔，禁止外部高频轮询。

---

## 典型刷机调用序列

```
1. host_status          → 确认空闲串口与面向板卡的本机 serverip（绝不触发串口复位）
2. tftp_control start   → 启动 TFTP，返回实际服务目录与可用 IP
3. serial_connect       → 打开串口（可设 dtr/rts、capture_file、reconnect_grace_s、prompt_pattern）
4. serial_expect_send   → 等 "Hit any key" → 发空格 → 支持列表多分支 expect_any（如 ["=>", "login:", "Kernel panic"]）
4a. serial_read(peek=true) → 需要先探查当前状态时无损窥视 RX 缓冲（不清空，后续 expect_send 仍可匹配）
4b. serial_set_baud     → 板端切波特率后就地改主机端速率（不断会话、capture 不断档）
5. serial_expect_send   → 发送升级命令并检查返回 output 中的实际烧写结果
6. serial_execute       → 进系统后直接执行测试命令（自动清残留、带 line_ending、剥回显与 ANSI 转义码）
7. serial_disconnect    → 收尾
8. tftp_control stop    → 关闭 TFTP
```

固件在构建服务器上时，先用 `file_pull` 拉到本地，再由板卡从 TFTP 下载；或用 `ssh_relay_upload` 直接经 Ubuntu 中转写入板卡。

---

## 宿主机只读工具组（host_readonly）

面向固件核对、大体积串口日志检索与端口占用排查的纯 Python 只读工具集（零写操作、零 Shell 执行、无需 Node.js）。所有文件操作均受 `project_dir`（若已配置，作为空路径与相对路径的默认根目录）、`staging_dir` 与 `readonly_allowed_dirs` 白名单根目录约束。

| 工具 | 参数 | 说明 |
|------|------|------|
| `host_list_directory` | `path=""`, `max_depth=1`, `include_hidden=false`, `max_entries=200` | 列出目录内容（默认 `project_dir`，未配置时回落 `staging_dir`），返回名称、类型、大小与修改时间 |
| `host_read_file` | `path`, `offset=1`, `limit=200`, `tail=0` | 读取 UTF-8 文本文件（1-based `offset`+`limit` 或 `tail` 读末尾 N 行，上限 500 行/64 KB，拒绝二进制文件） |
| `host_search_files` | `pattern`, `path=""`, `max_results=100` | 按通配符（如 `*.bin`、`*serial*.log`）递归查找文件 |
| `host_search_content` | `query`, `path=""`, `is_regex=false`, `ignore_case=true`, `file_glob="*"`, `context_lines=0`, `max_matches=100` | 按字面量或正则搜索文本内容（自动跳过二进制与 >16 MB 文件，支持前后上下文行） |
| `host_file_info` | `path`, `include_hash=false` | 查询文件/目录元数据；`include_hash=true` 时返回 MD5 与 SHA-256（≤512 MB） |
| `host_list_processes` | `name_filter=""`, `max_results=100` | 只读列出本机运行进程（PID、进程名、状态、命令行，支持关键字过滤） |

# ICA MCP Tools 使用指南

## 1. 快速开始

### 1.1 开发环境

普通使用直接安装安装包 `installer/Output/ica-mcp-server-setup-<version>.exe`，装完即用。源码开发使用仓库自带的虚拟环境（Windows）：

```powershell
# 安装/更新依赖（新包装进 winvenv，使用清华镜像）
.\winvenv\Scripts\pip install -e ".[dev]" -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 1.2 配置

本地配置文件位于 `config/mcp-server.config.json`（demo 示例见 [docs/README.md 的「配置」](docs/README.md#配置)，全字段说明见 [§3 配置参考](#3-配置参考)）。`token` 非空时，所有 HTTP 请求必须携带请求头 `X-MCP-Token: <token>`，否则返回 401。

### 1.3 启动服务器

```powershell
.\winvenv\Scripts\python -m mcp_tools.server
```

服务器默认监听 `0.0.0.0:3456`，使用 streamable-http 传输。

**单实例约定**：一台电脑只运行一个服务实例（否则两个实例会抢同一串口/端口）。重复启动会被拒绝：
- `python -m mcp_tools.server`：第二个实例启动时立即报「端口已被占用」退出
- GUI 点「启动服务」：端口已有服务监听时弹窗提示，不重复启动

### 1.4 在 MCP 客户端中注册

客户端 URL 为 `http://<服务端地址>:<port>/mcp`，`token` 非空时需带 `X-MCP-Token` 头。Claude Code、通用 `mcpServers`、Devin CLI 的完整配置样例，以及公网中继接入，见 [MCP-TOOLS.md 的「服务端与客户端配置」](MCP-TOOLS.md#服务端与客户端配置)。

---

## 2. 远程板卡工具（Remote Board）

通过 SSH 或串口连接远程设备，执行命令和传输文件。完整工具总览见 [docs/README.md 的「MCP 工具」](docs/README.md#mcp-工具)，各工具全部参数与返回值见 [MCP-TOOLS.md](MCP-TOOLS.md)。

### 2.1 SSH 用法示例

完整工具列表与参数见 [MCP-TOOLS.md「SSH 工具组」](MCP-TOOLS.md#ssh-工具组remote_board)。常用调用顺序：

```
# 连接设备
ssh_connect(host="192.168.1.20", port=22, username="root", password="password")
# → connection_id: "ssh://192.168.1.20:22"

# 执行命令
ssh_execute(connection_id="ssh://192.168.1.20:22", command="uname -a")

# 上传/下载文件
ssh_upload(connection_id="ssh://192.168.1.20:22", local_path="./a.txt", remote_path="/tmp/a.txt")
ssh_download(connection_id="ssh://192.168.1.20:22", remote_path="/etc/hostname", local_path="./hostname")

# 断开
ssh_disconnect(connection_id="ssh://192.168.1.20:22")
```

### 2.2 串口用法示例

完整工具列表与参数见 [MCP-TOOLS.md「Serial 工具组」](MCP-TOOLS.md#serial-工具组remote_board)。串口连接后即启动读线程（数据持续进内存缓冲并镜像到 `capture_file`）、掉线监控线程（每秒探测端口，拔线即报错）。`connection_id` 写法宽松：完整 ID、端口名（`COM3`）或省略（只有一个串口会话时）。

```
# 刷机前检查串口是否空闲
serial_status(port="COM3")
# → {"port": "COM3", "exists": true, "in_use": false, "error": ""}

# 打开串口（全程日志落盘到 staging_dir\logs\flash.log，追加模式）
serial_connect(port="COM3", baudrate=115200, capture_file="logs/flash.log")
# → connection_id: "serial://COM3"

# U-Boot 交互：等提示符 → 发命令 → 等响应，一次调用
serial_expect_send(
    connection_id="COM3",          # 或 "serial://COM3"；单会话时可省略
    pre_pattern="WA7220-G #",
    send_data="tftp wa7220-g_nand.bin\r\n",
    post_pattern="re:Load address|Bytes received",
    timeout_s=180,
)
# → {"pre_matched": true, "post_matched": true, "matched_text": "...",
#    "timed_out": false, "ignored_stale_bytes": 0, "ignored_echo_bytes": 26,
#    "matched_after_send": true}

# 换波特率（不必断开重连，capture 不断档）
serial_set_baud(connection_id="COM3", baudrate=921600)

# 裸读一段输出（默认取走即清、50ms 静默合并；peek=True 可无损查看当前缓冲）
serial_read(connection_id="COM3", timeout_s=5, idle_timeout_s=0.05, peek=False)

# 关闭
serial_disconnect(connection_id="COM3")
```

`pre_pattern` 超时不会发送任何数据，并在 `output` 中返回等待期收到的尾部输出；`post_pattern` 超时会返回已发送状态；设备掉线立即报错而非等待超时。`pre_pattern`/`post_pattern` 均支持单字符串或列表多分支（`expect_any`，流中最早命中的分支胜出并返回 `*_matched_index`），以 `re:` 开头时按正则解释，否则按字面匹配。

`post_pattern` 默认**只在发送之后到达的数据中匹配**：发送前的残留缓冲被丢弃（`ignored_stale_bytes`）、命令回显行被吸收（`ignored_echo_bytes`），因此 `post_matched: true` 一定表示设备在命令之后产生了该标志，不会被上一步残留或回显（如 `=> run upgrade_all`）误命中；`matched_after_send: true` 是对应的判定字段。需要旧行为时传 `legacy_match=true`。

### 2.3 `sc_board` 插件工具

`tftp_control`、`poe_control`、`tunnel_control`、`file_pull`、`file_get` 的功能与参数详见 [docs/README.md](docs/README.md#文件tftp-与电源控制extensionssc_board-插件) 与 [MCP-TOOLS.md「sc_board 插件工具组」](MCP-TOOLS.md#sc_board-插件工具组)。文件类路径参数都必须落在 `staging_dir` 内，`..` 穿越与外部绝对路径会被拒绝；`file_pull` 的 `password` 仅本次调用使用，不落盘。

---

## 3. 配置参考

配置文件路径 `config/mcp-server.config.json`（JSON 示例见 [docs/README.md 的「配置」](docs/README.md#配置)）：

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `port` | int | 3456 | 服务器监听端口 |
| `plugin_scan_path` | string | `"./extensions/"` | 插件扫描目录 |
| `token` | string | `""` | HTTP 鉴权令牌；空 = 不鉴权，请求头用 `X-MCP-Token` |
| `project_dir` | string | `""` | 项目文件夹（可选）：宿主机只读工具（`host_*`）默认根目录，自动加入只读白名单；GUI 支持原生文件夹选择对话框 |
| `staging_dir` | string | `D:\ica-mcp` | 唯一交换目录：固件、串口日志，也是 TFTP 根目录（随安装包默认为 `{app}\files`，兼容旧键 `work_dir`） |
| `readonly_allowed_dirs` | array | `[]` | 只读宿主机工具（`host_*`）额外允许访问的根目录列表（默认始终包含 `project_dir` 与 `staging_dir`） |
| `tftp_backend` | string | `"builtin"` | TFTP 后端开关：`"builtin"`（纯 Python 内置，默认）或 `"tftpd32"`（外置） |
| `tftp_port` | int | 69 | 内置 TFTP UDP 监听端口（`0` 为系统随机端口） |
| `tftpd32_dir` | string | `D:\ica-mcp\tftpd32` | `tftpd32.exe` 与 `Tftpd32.ini` 所在目录（随安装包自动同步，留空自动查找内置目录；仅 `tftp_backend="tftpd32"` 时使用） |
| `server_host` | string | `""` | `file_pull` / `tunnel` / `ssh_relay_upload` 默认构建服务器主机 |
| `server_port` | int | 22 | 构建服务器 SSH 端口 |
| `server_user` | string | `""` | `file_pull` / `tunnel` 默认用户名 |
| `server_key_path` | string | `""` | 可选：构建服务器 SSH 私钥路径（空 = 密码认证） |
| `serial_rx_max_mb` | int | 1 | 串口接收缓冲上限（MB，超限丢最老字节） |
| `serial_default_baud` | int | 115200 | `serial_connect` 未指定波特率时使用 |
| `tunnel_forwards` | array | `[]` | 反向隧道转发表：每项 `{"local_port", "target_host", "target_port"}`，服务器上 `127.0.0.1:<local_port>` → DUT `<target_host>:<target_port>` |
| `reconnect_interval_s` | int | 15 | 隧道看门狗检测间隔（秒） |
| `poe_enabled` | bool | false | 是否启用 TP-LINK PoE 交换机上下电控制 |
| `poe_host` | string | `""` | PoE 交换机管理 IP |
| `poe_user` | string | `"root"` | PoE 交换机登录用户名 |
| `poe_password` | string | `""` | PoE 交换机登录密码（本地填写；服务端自动执行 `securityEncode` 混淆） |
| `poe_ports` | array | `[]` | 1–4 口与板卡串口/IP 映射：`[{"port": 1, "serial": "COM3", "ip": "192.168.1.10"}]` |
| `relay_enabled` | bool | false | 是否后台运行公网中转客户端（`server.py` 启动时自动连接） |
| `relay_worker_url` | string | `""` | Worker 地址 `WORKER_WS_URL`（如 `wss://dc.monci.top/device/connect`，兼容别名 `worker_ws_url`） |
| `relay_token` | string | `""` | 设备 Token `DEVICE_TOKEN`（来自 `<origin>/admin` 后台或 Worker Secrets，兼容别名 `device_token`） |
| `relay_name` | string | `""` | 设备 ID `deviceId`（仅 `A-Za-z0-9_-`，空 = `default`，兼容别名 `device_id`）；客户端显示名为 `Ica-mcp-<deviceId>` |
| `relay_local_url` | string | `http://127.0.0.1:3456/mcp` | 被中转的本地 FastMCP 地址 |
| `relay_local_token` | string | `""` | 本地服务 `X-MCP-Token`（`token` 为空时无需设置） |

配置文件不存在时全部使用代码内默认值。

---

## 4. 公网中转（跨网访问）

Remote PC 与 Test PC 不在同一局域网、双方都没有公网 IPv4 时，通过 Cloudflare Worker 中转访问 MCP 服务。Test PC 主动出站连 Worker 的 WebSocket，因此无需端口映射；Worker 不感知 MCP 协议，工具列表由 Test PC 本地服务决定。

公网链接推导规则：将 `relay_worker_url`（如 `wss://dc.monci.top/device/connect`）的 `wss://` 换成 `https://` 并去掉路径得到 `<origin>`；`relay_name`（GUI 显示 `设备 ID`）为空或 `default` 时客户端填 `<origin>/mcp`（显示 `Ica-mcp-default`），填写具体设备名（如 `a003721`）时填 `<origin>/d/<relay_name>/mcp`（显示 `Ica-mcp-a003721`）；在线状态检查为 `<origin>/health?deviceId=<relay_name>`，设备 Token 管理后台为 `<origin>/admin`。GUI「帮助」页也会按当前设置实时推导出上述链接并展示完整 OAuth 2.1 接入参数。详细配置与错误定位见 [MCP-TOOLS.md 的「服务端与客户端配置」](MCP-TOOLS.md#服务端与客户端配置)。常用命令：

```powershell
# Test PC 侧：relay_enabled=true 时 server 启动会自动后台连接；也可独立运行
.\winvenv\Scripts\python -m mcp_tools.relay_client
```

日志出现 `Bridge connected: <worker_url>?deviceId=…` 即接入成功，断线自动指数退避重连（1s→30s）。架构原理见 [docs/architecture.md](docs/architecture.md) 的公网中转节。

## 5. 测试

```powershell
# 运行所有测试
.\winvenv\Scripts\pytest

# 运行并查看覆盖率
.\winvenv\Scripts\pytest --cov=mcp_tools --cov-report=term-missing
```

---

## 6. 故障排除

### 6.1 连接被拒绝

```
httpx.ConnectError
```

**原因**：MCP 服务未启动，或 `MCP_URL` 端口/路径不对

**解决**：确认 `python -m mcp_tools.server` 已运行，`MCP_URL` 指向 `http://localhost:3456/mcp`

### 6.2 串口读取为空

**原因**：`serial_read` 是「取走即清」——返回的是自上次读取以来累计的数据；这段时间设备没有输出时返回 `(no data)`

**解决**：优先用 `serial_expect_send`（等→发→等 一次完成）；确需裸读时加大 `timeout_s`。设备掉线会直接报 `disconnected`，而不是等超时

### 6.3 请求返回 401

**原因**：局域网直连时服务端 `config.token` 非空但未携带正确的 `X-MCP-Token` 头；公网桥接下报 401 则是 OAuth Access Token 缺失/过期（或 Bridge 侧 `relay_token` 配置错误）。

**解决**：设置环境变量 `MCP_TOKEN=<token>`（`mcp_board.py` 会自动带上），MCP 客户端配置中添加同名请求头，并核对配置文件里的 `token`。401/503 的完整定位表见 [MCP-TOOLS.md 的「连接错误定位」](MCP-TOOLS.md#连接错误定位)。

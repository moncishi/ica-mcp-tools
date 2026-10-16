# ICA MCP Tools 使用指南

## 1. 快速开始

### 1.1 开发环境

普通使用直接安装安装包 `installer/Output/ica-mcp-server-setup-<version>.exe`，装完即用。源码开发使用仓库自带的虚拟环境（Windows）：

```powershell
# 安装/更新依赖（新包装进 winvenv，使用清华镜像）
.\winvenv\Scripts\pip install -e ".[dev]" -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 1.2 配置

编辑 `config/mcp-server.config.json`：

```json
{
  "port": 3456,
  "plugin_scan_path": "./extensions/",
  "token": "",
  "work_dir": "D:\\ica-mcp",
  "tftpd32_dir": "D:\\004.software\\tftpd客户服务端",
  "server_host": "<build-server-ip>",
  "server_user": "<username>",
  "serial_rx_max_mb": 1,
  "serial_default_baud": 115200,
  "tunnel_forwards": [
    {"local_port": 19400, "target_host": "192.168.1.1", "target_port": 22},
    {"local_port": 19200, "target_host": "192.168.1.1", "target_port": 23}
  ],
  "reconnect_interval_s": 15
}
```

`token` 非空时，所有 HTTP 请求必须携带请求头 `X-MCP-Token: <token>`，否则返回 401。

### 1.3 启动服务器

```powershell
.\winvenv\Scripts\python -m mcp_tools.server
```

服务器默认监听 `0.0.0.0:3456`，使用 streamable-http 传输。

### 1.4 在 Claude Code 中注册

在 `~/.claude/settings.json` 或项目的 `.claude/settings.json` 中添加：

```json
{
  "mcpServers": {
    "personal-tools": {
      "type": "url",
      "url": "http://192.168.1.10:3456/mcp"
    }
  }
}
```

---

## 2. 远程板卡工具（Remote Board）

通过 SSH 或串口连接远程设备，执行命令和传输文件。

### 2.1 SSH 工具

| 工具名 | 功能 |
|--------|------|
| `ssh_connect` | 建立 SSH 连接并返回 `connection_id` |
| `ssh_disconnect` | 关闭 SSH 连接 |
| `ssh_execute` | 在已连接设备上执行命令 |
| `ssh_upload` | 通过 SFTP 上传文件，不可用时回退到传统 SCP |
| `ssh_download` | 通过 SFTP 下载文件，不可用时回退到传统 SCP |
| `ssh_relay_upload` | Windows 从 Ubuntu 拉取文件后转发到开发板 |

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

### 2.2 串口工具

| 工具名 | 功能 |
|--------|------|
| `serial_status` | 查询串口状态（是否存在、是否被占用），用于刷机前检查 |
| `serial_connect` | 打开串口并返回 `connection_id`；可带 `capture_file` 让全程原始输出落盘（路径必须在 `work_dir` 内） |
| `serial_disconnect` | 关闭串口并结束后台线程 |
| `serial_expect_send` | **等提示符 → 发命令 → 等响应标志**，一次调用完成一轮 U-Boot 交互；post 匹配只认发送后的新数据 |
| `serial_send` | 向串口写入文本（支持 `\xNN` 转义），不等待响应 |
| `serial_read` | 取走并清空累计收到的数据（读线程全程在采集） |
| `serial_set_baud` | 就地改波特率，不必断开重连（`capture_file` 时间线零断档） |

串口连接后即启动读线程（数据持续进内存缓冲并镜像到 `capture_file`）、掉线监控线程（每秒探测端口，拔线即报错）。`connection_id` 写法宽松：完整 ID、端口名（`COM3`）或省略（只有一个串口会话时）。

```
# 刷机前检查串口是否空闲
serial_status(port="COM3")
# → {"port": "COM3", "exists": true, "in_use": false, "error": ""}

# 打开串口（全程日志落盘到 work_dir\logs\flash.log，追加模式）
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

# 裸读一段输出（取走即清）
serial_read(connection_id="COM3", timeout_s=5)

# 关闭
serial_disconnect(connection_id="COM3")
```

`pre_pattern` 超时不会发送任何数据；`post_pattern` 超时会返回已发送状态；设备掉线立即报错而非等待超时。`pre_pattern`/`post_pattern` 以 `re:` 开头时按正则解释，否则按字面匹配。

`post_pattern` 默认**只在发送之后到达的数据中匹配**：发送前的残留缓冲被丢弃（`ignored_stale_bytes`）、命令回显行被吸收（`ignored_echo_bytes`），因此 `post_matched: true` 一定表示设备在命令之后产生了该标志，不会被上一步残留或回显（如 `=> run upgrade_all`）误命中；`matched_after_send: true` 是对应的判定字段。需要旧行为时传 `legacy_match=true`。

### 2.3 文件与 TFTP 工具（`extensions/sc_board` 插件）

| 工具名 | 功能 |
|--------|------|
| `file_pull` | 从构建服务器 scp 拉取编译产物到 `work_dir`（即 TFTP 根），返回 `size`/`sha256`/`local_path` |
| `tftp_control` | `start`/`stop`/`status` 控制 TFTPD32，默认服务 `work_dir` |
| `tunnel_control` | `start`/`stop`/`status` 管理 SSH 反向隧道：把 DUT 端口映射为 build server 上的 `127.0.0.1:<local_port>`；`start` 需要 `password`（仅内存，不落盘），看门狗每 `reconnect_interval_s` 秒检测掉线自动重连 |
| `file_get` | 读取 `work_dir` 下文件（如串口日志）并以 base64 回传 |

三个工具的路径参数都必须落在 `work_dir` 内，`..` 穿越与外部绝对路径会被拒绝。`file_pull` 的 `password` 仅本次调用使用，不落盘。

---

## 3. 配置参考

`config/mcp-server.config.json`：

```json
{
  "port": 3456,
  "plugin_scan_path": "./extensions/",
  "token": "",
  "work_dir": "D:\\ica-mcp",
  "tftpd32_dir": "D:\\004.software\\tftpd客户服务端",
  "server_host": "<build-server-ip>",
  "server_user": "<username>",
  "serial_rx_max_mb": 1,
  "serial_default_baud": 115200,
  "tunnel_forwards": [
    {"local_port": 19400, "target_host": "192.168.1.1", "target_port": 22},
    {"local_port": 19200, "target_host": "192.168.1.1", "target_port": 23}
  ],
  "reconnect_interval_s": 15
}
```

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `port` | int | 3456 | 服务器监听端口 |
| `plugin_scan_path` | string | `"./extensions/"` | 插件扫描目录 |
| `token` | string | `""` | HTTP 鉴权令牌；空 = 不鉴权，请求头用 `X-MCP-Token` |
| `work_dir` | string | `D:\ica-mcp` | 唯一交换目录：固件、串口日志，也是 TFTP 根目录 |
| `tftpd32_dir` | string | `D:\004.software\tftpd客户服务端` | `tftpd32.exe` 与 `Tftpd32.ini` 所在目录 |
| `server_host` | string | `<build-server-ip>` | `file_pull` 的 scp 源主机 |
| `server_user` | string | `<username>` | `file_pull` 的 scp 用户名 |
| `serial_rx_max_mb` | int | 1 | 串口接收缓冲上限（MB，超限丢最老字节） |
| `serial_default_baud` | int | 115200 | `serial_connect` 未指定波特率时使用 |
| `tunnel_forwards` | array | `[]` | 反向隧道转发表：每项 `{"local_port", "target_host", "target_port"}`，服务器上 `127.0.0.1:<local_port>` → DUT `<target_host>:<target_port>` |
| `reconnect_interval_s` | int | 15 | 隧道看门狗检测间隔（秒） |

配置文件不存在时全部使用代码内默认值。

---

## 4. 测试

```powershell
# 运行所有测试
.\winvenv\Scripts\pytest

# 运行并查看覆盖率
.\winvenv\Scripts\pytest --cov=mcp_tools --cov-report=term-missing
```

---

## 5. 故障排除

### 5.1 连接被拒绝

```
httpx.ConnectError
```

**原因**：MCP 服务未启动，或 `MCP_URL` 端口/路径不对

**解决**：确认 `python -m mcp_tools.server` 已运行，`MCP_URL` 指向 `http://localhost:3456/mcp`

### 5.2 串口读取为空

**原因**：`serial_read` 是「取走即清」——返回的是自上次读取以来累计的数据；这段时间设备没有输出时返回 `(no data)`

**解决**：优先用 `serial_expect_send`（等→发→等 一次完成）；确需裸读时加大 `timeout_s`。设备掉线会直接报 `disconnected`，而不是等超时

### 5.3 请求返回 401

```
HTTP_ERROR: 401 — {"error":"unauthorized"}
```

**原因**：服务端 `config.token` 非空，但请求未携带（或携带了错误的）`X-MCP-Token` 头

**解决**：设置环境变量 `MCP_TOKEN=<token>`（`mcp_board.py` 会自动带上），MCP 客户端配置中添加同名请求头，并核对配置文件里的 `token`

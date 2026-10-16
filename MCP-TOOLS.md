# MCP Tools 使用文档

`ica-mcp-server` 对外暴露的全部 MCP 工具参考。服务端以 **streamable-http** 方式运行在 `0.0.0.0:3456`（端口可在配置文件中修改），MCP 客户端通过 HTTP 连接并调用以下工具。

## 目录

- [通用说明](#通用说明)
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

### 工作目录（work_dir）

所有文件类工具（`ssh_upload` 的本地路径、`capture_file`、`tftp_control` 的 `directory`、`file_pull` 的输出、`file_get` 的读取范围）都限定在配置的 `work_dir` 之内，防止误操作服务器文件系统。默认为安装目录下的 `files`（Windows 安装包为 `D:\ica-mcp\files`）。

### 路径约定

- "本地" = MCP server 所在主机（运行本服务的机器）。
- `ssh_upload` / `ssh_download` 中的本地路径、串口 `capture_file` 均指 server 主机路径。

### 鉴权

配置 `token` 非空时，MCP 客户端连接需携带该 token；留空则不鉴权。

### 参数名拼错时

传了未知参数或拼错参数名时，错误信息末尾会附上该工具的完整参数表（`Available params for <tool> (* = required): port*, baudrate, capture_file`），照表一次重试即可，无需回查文档。

---

## SSH 工具组（remote_board）

针对目标板卡（通常是 ARM 开发板）的 SSH 远程控制。

### ssh_connect

建立到目标板卡的 SSH 连接。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `host` | str | 必填 | 目标主机 IP 或域名 |
| `port` | int | `22` | SSH 端口 |
| `username` | str | 必填 | 登录用户名 |
| `password` | str | 必填 | 登录密码 |
| `timeout` | float | `30.0` | 连接超时（秒） |

**返回**：`"Connected: ssh://{host}:{port}"`

### ssh_disconnect

断开并关闭指定 SSH 连接。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | `ssh_connect` 返回的连接 ID |

**返回**：`"Disconnected: {connection_id}"`

### ssh_execute

在远程主机上执行一条 shell 命令并等待完成。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 必填 | 活动 SSH 连接 ID |
| `command` | str | 必填 | 要执行的 shell 命令 |
| `timeout_s` | float | `30.0` | 命令超时（秒） |

**返回**：包含 `stdout`、`stderr`、`exit_code` 的结构化结果。

### ssh_upload

从 MCP server 主机上传文件到远程主机（优先 SFTP，失败自动回退 SCP）。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 活动 SSH 连接 ID |
| `local_path` | str | server 主机上的源文件路径 |
| `remote_path` | str | 远程主机上的目标路径 |

**返回**：成功/失败信息。

### ssh_download

从远程主机下载文件到 MCP server 主机。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 活动 SSH 连接 ID |
| `remote_path` | str | 远程主机上的源文件路径 |
| `local_path` | str | server 主机上的目标路径 |

**返回**：成功/失败信息。

### ssh_relay_upload

中转上传：从**另一台 Ubuntu 主机**取文件，经 MCP server 中转后写入 SSH 目标机。典型场景：构建服务器产出 → 板卡。

流程：Ubuntu 拉到 server 临时目录 → 上传到目标 → **删除临时副本**。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 必填 | 目标板卡的 SSH 连接 ID |
| `source_host` | str | 必填 | 源 Ubuntu 主机地址 |
| `source_username` | str | 必填 | 源主机用户名 |
| `source_path` | str | 必填 | 源文件在 Ubuntu 上的路径 |
| `remote_path` | str | 必填 | 目标板卡上的路径 |
| `source_password` | str | `""` | 源主机密码 |
| `source_port` | int | `22` | 源主机 SSH 端口 |
| `timeout_s` | float | `60.0` | 超时（秒） |

**返回**：`{"size", "md5", "sha256", ...}` 校验信息（与 file_pull 一致的风格）。

---

## Serial 工具组（remote_board）

通过串口与板卡交互，是 U-Boot / 内核刷机脚本的核心原语。

### serial_status

查询串口状态（是否存在、是否被占用），用于刷机前检查。

| 参数 | 类型 | 说明 |
|------|------|------|
| `port` | str | 串口名，如 `COM3` 或 `/dev/ttyUSB0` |

**返回**：`{"port", "exists", "in_use", "error"}`

### serial_connect

打开串口连接，后台线程持续读取数据。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `port` | str | 必填 | 串口名 |
| `baudrate` | int | `0` | 波特率；`0` 表示使用配置的默认值（默认 115200） |
| `capture_file` | str | `""` | 可选：将全部接收数据落盘到 work_dir 内的文件。**追加模式**：重连时传同一路径即续写同一条时间线 |

**返回**：`"Connected: serial://{port}"`。同一端口重复 connect 会自动先断开旧会话（Windows 端口独占）。重连未传 `capture_file` 时返回中附带警告（采集已停止）；仅换波特率请用 [`serial_set_baud`](#serial_set_baud)，不要断开重连。

### serial_disconnect

关闭串口连接。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 可省略：完整 ID / 端口名（`COM3`）/ 单会话时留空，见[连接 ID](#连接-idconnection_id) |

**返回**：`"Disconnected: {connection_id}"`

### serial_send

向串口写入数据，不等待响应（响应用 `serial_read` 读取）。

| 参数 | 类型 | 说明 |
|------|------|------|
| `connection_id` | str | 可省略：见[连接 ID](#连接-idconnection_id) |
| `data` | str | 要写入的文本；支持 `\xNN` 转义，如 `"\x03"` 发送 Ctrl+C |

**返回**：`"Sent {n} bytes"`

### serial_expect_send

**"等待提示符 → 发送 → 等待响应"三步合一**，刷机脚本的基本操作单元。等待期间逐行消费旧输出，设备持续刷屏也不会卡住会话。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 可省略 | 见[连接 ID](#连接-idconnection_id) |
| `pre_pattern` | str | `""` | 发送前等待的文本（或 `re:<正则>`）；空 = 立即发送；等待超时则跳过发送 |
| `send_data` | str | `""` | 要写入的数据；支持 `\xNN` 转义；空 = 只等待 |
| `post_pattern` | str | `""` | 发送后等待的文本（或 `re:<正则>`）；空 = 不等待 |
| `timeout_s` | float | `10.0` | 每个等待阶段各自的超时（秒） |
| `legacy_match` | bool | `false` | `true` 恢复旧行为（可命中发送前残留与命令回显），一般不需要 |

**严格 post 匹配**（默认）：`post_pattern` 只在**发送之后**到达的数据中匹配——发送前的残留缓冲被丢弃（计数见 `ignored_stale_bytes`），命令回显行被吸收（计数见 `ignored_echo_bytes`）。因此 `post_matched: true` 真正表示"设备在你的命令之后产生了该 pattern"，不会被 `=> run upgrade_all` 的回显或上一步残留误命中（客户实测踩过的假完成）。丢弃的字节不会丢失：`capture_file` 里有完整记录。`send_data` 为空（纯等待）时保持旧语义，可匹配调用前已积压的数据。

**返回**：`{"pre_matched", "post_matched", "matched_text", "timed_out", "ignored_stale_bytes", "ignored_echo_bytes", "matched_after_send"}`
- 未指定的等待阶段对应字段为 `True`（视为通过）；
- 只有所请求的 pattern 在超时内没出现时 `timed_out` 才为 `True`；
- `matched_after_send` 为 `true` 才表示 post 匹配命中的是发送后的新数据。

**示例**（等 U-Boot 提示符后按任意键进入）：

```json
{
  "connection_id": "serial://COM3:115200",
  "pre_pattern": "Hit any key to stop autoboot",
  "send_data": " ",
  "post_pattern": "=>",
  "timeout_s": 10.0
}
```

### serial_read

读取设备迄今发出的全部数据并清空缓冲区（读取后台线程一直在采集，此调用返回自上次读取以来积压的内容）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `connection_id` | str | 可省略 | 见[连接 ID](#连接-idconnection_id) |
| `timeout_s` | float | `5.0` | 等待新数据的时长（秒） |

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

启动 / 停止 / 查询内置 tftpd32 服务。刷机时给板卡提供固件下载源。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `action` | str | 必填 | `start` / `stop` / `status` |
| `directory` | str | `""` | TFTP 根目录（仅 start 有效）；限 work_dir 内；空 = 使用配置的 `tftpd32_dir`/work_dir |

**返回**：`{"running": bool, "tftp_dir": str}`

### tunnel_control

管理到构建服务器的反向 SSH 隧道（start 时需提供服务器密码，密码仅存内存、不落盘）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `action` | str | 必填 | `start` / `stop` / `status` |
| `password` | str | `""` | 构建服务器密码（仅 start 需要） |

start 前提：配置中 `tunnel_forwards` 非空（定义端口转发规则）。

**返回**：`{"transport_active": bool, "forwards": [...], "reconnect_count": int}`

### file_pull

从构建服务器拉取产物文件到本地 work_dir（经由隧道/直连 SCP）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `source_path` | str | 必填 | 构建服务器上的文件路径 |
| `password` | str | 必填 | 构建服务器密码 |
| `local_name` | str | `""` | 本地保存文件名（work_dir 内）；空 = 保留原文件名 |

**返回**：`{"size", "md5", "sha256", "local_path"}`

### file_get

读取 work_dir 内的文件内容，以 base64 返回（供 MCP 客户端取回产物）。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `filename` | str | 必填 | work_dir 内的文件名 |
| `max_bytes` | int | `67108864`（64MB） | 读取大小上限 |

**返回**：`{"content_b64": str, "size": int}`

---

## 典型刷机调用序列

```
1. serial_status        → 确认串口空闲
2. tftp_control start   → 启动 TFTP，目录指向固件
3. serial_connect       → 打开串口（可带 capture_file 留档）
4. serial_expect_send   → 等 "Hit any key" → 发空格 → 等 U-Boot "=>"
4b. serial_set_baud     → 需要切换速率时就地改波特率（不必重连，capture 不断档）
5. serial_send          → 设置 bootargs / tftp 命令（或逐条 expect_send）
6. serial_read          → 观察下载与烧写日志
7. serial_disconnect    → 收尾
8. tftp_control stop    → 关闭 TFTP
```

固件在构建服务器上时，先用 `file_pull` 拉到本地，再由板卡从 TFTP 下载；或用 `ssh_relay_upload` 直接经 Ubuntu 中转写入板卡。

# ica-mcp-server 工具参考手册（MCP-TOOLS）

`ica-mcp-server` 通过 **Streamable HTTP**（`stateless_http=true`，端点 `/mcp`）对外暴露 **30 个 MCP 工具**，覆盖 **环境发现与宿主机只读（7）**、**SSH（10）**、**串口（8）** 与 **板卡扩展 `sc_board`（5）**。

---

## 1. 核心心智模型与防踩坑红线

1. **“本地”指 Test PC（运行 `ica-mcp-server` 的宿主机）**，“远程”指通过 SSH 或串口连接的目标开发板/构建机。
2. **两个目录边界严格分离**：
   - **`project_dir`（项目文件夹，可选）**：宿主机只读工具（`host_*`）的**默认根目录**，用于看代码、查文档、检索日志；未配置时回落到 `staging_dir`。
   - **`staging_dir`（文件交换目录，安装包默认 `D:\ica-mcp\files`）**：所有读写交换与硬件传输工具（`ssh_upload`、`ssh_download`、`serial_connect.capture_file`、`tftp_control`、`file_pull`、`file_get`）的**唯一合法沙盒**，拒绝 `..` 穿越与外部绝对路径。
3. **零复位探测**：严禁通过打开串口来判断端口是否存在；优先调用 `host_status` 或 `serial_status`（仅读系统枚举与内存会话表，绝不触碰 DTR/RTS）。
4. **连接 ID（`connection_id`）**：
   - SSH 格式为 `ssh://{host}:{port}`；串口格式为 `serial://{port}`。
   - 串口工具支持宽松写法：完整 ID（`serial://COM3`）、仅端口名（`COM3`，大小写不敏感）或**单会话时直接省略**。
5. **串口换行与回显规则**：
   - `serial_execute` 自动清残留、追加连接级 `line_ending`、剥离回显与 ANSI 转义码。
   - `serial_send` **按原样发送，不自动追加换行**（U-Boot 多数只认 `\r`）。
   - `serial_expect_send` 默认 `append_line_ending=false`（保护空格/按键输入），且严格只匹配发送后到达的新数据（自动丢弃发送前残留与命令回显）。
   - 仅切换波特率请用 `serial_set_baud`，不要断开重连（可保持 `capture_file` 不断档）。
6. **PoE 防过载**：TP-LINK 交换机管理 CPU 较弱，`poe_control` 内部已串行加锁与限频，**禁止外部高频轮询**。
7. **参数纠错自愈**：调用时若拼错参数名，报错末尾会自动返回该工具完整参数列表（`Available params for <tool> (* = required): ...`），直接按提示重试即可。

---

## 2. 工具选型速查表

| 任务场景 | 推荐工具 | 避免误用 |
| :--- | :--- | :--- |
| 查看串口列表、本机出站 IP、`project_dir`/`staging_dir`、PoE 映射 | `host_status(target_host=...)` | 不要靠 `serial_connect` 试探端口 |
| 读取项目代码、配置或 UTF-8 文本日志 | `host_read_file` / `host_search_content` | 不要用 `file_get`（它返回 base64 且仅限 `staging_dir`） |
| 传输二进制固件或按字节偏移抓取 `staging_dir` 文件 | `file_get`（base64） | `host_read_file` 会拒绝二进制文件 |
| 远程板卡单条命令 + 精确 `exit_code`/`stderr` | `ssh_execute` | 无需开 PTY Shell |
| 远程板卡连续 `cd`/`export`/交互子菜单 | `ssh_shell_open` → `ssh_shell_exec` / `ssh_shell_send` | `ssh_execute` 每次都是独立无状态会话 |
| 串口稳定提示符下跑命令（Linux Shell / U-Boot 命令行） | `serial_execute` | 省去手动拼换行和清回显 |
| 串口“等提示 → 按键/发命令 → 等单/多分支响应” | `serial_expect_send`（支持列表 `expect_any`） | 不要用 `serial_send` + `sleep` + `serial_read` 拼凑 |
| 仅发控制键（如 `\x03` Ctrl+C）或原始字节流 | `serial_send` | 注意需自行带 `\r`/`\n` |
| 不清空缓冲先查看板卡当前吐出的日志 | `serial_read(peek=true)` | 默认 `peek=false` 会消费缓冲 |
| 构建机产物拉到 Test PC 供 TFTP 刷机 | `file_pull` + `tftp_control` | 若直接 SSH 写板卡可用 `ssh_relay_upload` |

---

## 3. 全部 30 个工具详细契约

### 3.1 环境发现与宿主机只读（7 个）

除 `host_status` 与 `host_list_processes` 外，其余 5 个只读文件工具均为纯 Python 实现（零写操作、零 Shell 执行），所有路径受 **`project_dir`（默认根目录）+ `staging_dir` + `readonly_allowed_dirs`** 白名单约束。

| 工具 | 参数（带默认） | 说明与关键返回值 |
| :--- | :--- | :--- |
| **`host_status`** | `target_host=""` | 枚举串口（零复位）、活跃会话、IPv4 网卡（传 `target_host` 时 UDP 探测出站 `preferred_ip`）、`project_dir`、`staging_dir` 与 PoE 映射。返回 `{"serial_ports", "connections", "network", "project_dir", "staging_dir", "poe"}`。 |
| **`host_list_directory`** | `path=""`, `max_depth=1`, `include_hidden=false`, `max_entries=200` | 列出目录树（空/相对路径默认基于 `project_dir`，未配置时回落 `staging_dir`；`max_depth` 上限 4）。返回 `{"path", "entries": [{"name", "type", "size", "mtime"}], "truncated"}`。 |
| **`host_read_file`** | `path`（必填）, `offset=1`, `limit=200`, `tail=0` | 按 1-based 行号或末尾 `tail` 行读取 UTF-8 文本（单次上限 500 行 / 64 KB，自动拒绝二进制文件）。返回 `{"path", "content", "start_line", "end_line", "total_lines", "truncated"}`。 |
| **`host_search_files`** | `pattern`（必填）, `path=""`, `max_results=100` | 按通配符（如 `*.c`、`*serial*.log`）递归查找文件名。返回 `{"root", "pattern", "matches", "truncated"}`。 |
| **`host_search_content`** | `query`（必填）, `path=""`, `is_regex=false`, `ignore_case=true`, `file_glob="*"`, `context_lines=0`, `max_matches=100` | 按字面量或正则搜索文本内容（自动跳过二进制与 >16 MB 文件，支持前后上下文行）。返回 `{"root", "query", "matches", "truncated"}`。 |
| **`host_file_info`** | `path`（必填）, `include_hash=false` | 查询文件/目录元数据；`include_hash=true` 时计算 MD5 与 SHA-256（≤512 MB）。返回 `{"path", "exists", "type", "size", "mtime", "md5", "sha256"}`。 |
| **`host_list_processes`** | `name_filter=""`, `max_results=100` | 只读枚举宿主机进程快照（支持按进程名关键字过滤）。返回 `{"processes": [{"pid", "name", "status", "cmdline", "memory_mb"}], "total"}`。 |

---

### 3.2 SSH 远程板卡控制（10 个）

| 工具 | 参数（带默认） | 说明与关键返回值 |
| :--- | :--- | :--- |
| **`ssh_connect`** | `host`（必填）, `port=22`, `username=""`, `password=""`, `private_key=""`, `timeout=30.0` | 建立 SSH 连接（同地址重连自动断旧会话）。无密码设备（如 OpenWrt/Dropbear 默认 `root`）将 `password` 留空即可，自动按 `none` → 空密码 → `keyboard-interactive` 认证。返回 `"Connected: ssh://{host}:{port}"`。 |
| **`ssh_disconnect`** | `connection_id`（必填） | 关闭指定 SSH 连接并清理注册表。 |
| **`ssh_execute`** | `connection_id`（必填）, `command`（必填）, `timeout_s=30.0` | 单次隔离 `exec_command` 执行，精确返回 `stdout`、`[stderr]` 与 `exit_code`；死连接自动清理注册表。 |
| **`ssh_shell_open`** | `connection_id`（必填）, `term="vt100"`, `width=160`, `height=48`, `wait_s=1.0` | 开启持久化交互 PTY Shell（幂等），保持 `cd`/环境变量上下文，返回初始 Banner。 |
| **`ssh_shell_exec`** | `connection_id`（必填）, `command`（必填）, `prompt_pattern=""`, `timeout_s=30.0` | 在持久 PTY 中执行命令；默认用哨兵提取精确 `exit_code`，交互式 CLI 可传 `prompt_pattern`（如 `"=>"` 或 `"re:..."`）。 |
| **`ssh_shell_send`** | `connection_id`（必填）, `data=""`, `read_timeout_s=0.5` | 向持久 PTY 发送原始字节/控制符（如 `"\x03"`）或交互应答并读取回显。 |
| **`ssh_shell_close`** | `connection_id`（必填） | 关闭持久 PTY Shell 通道（不影响底层 SSH 连接）。 |
| **`ssh_upload`** | `connection_id`（必填）, `local_path`（必填）, `remote_path`（必填） | 从 `staging_dir` 上传文件到目标板卡（优先 SFTP，运行期异常自动回退 SCP）。 |
| **`ssh_download`** | `connection_id`（必填）, `remote_path`（必填）, `local_path`（必填） | 从目标板卡下载文件到 `staging_dir` 精确路径（自动建父目录，SFTP 失败回退 SCP）。 |
| **`ssh_relay_upload`** | `connection_id`（必填）, `source_path`（必填）, `remote_path`（必填）, `source_host=""`, `source_username=""`, `source_password=""`, `source_port=0`, `timeout_s=60.0` | 经 Test PC 中转：从构建机拉取临时文件 → 上传目标板卡 → 删除临时副本。`source_*` 留空/0 时自动回退 `config.server_*`（支持 `server_key_path`）。返回 `{"size", "md5", "sha256", ...}`。 |

---

### 3.3 Serial 串口控制（8 个）

| 工具 | 参数（带默认） | 说明与关键返回值 |
| :--- | :--- | :--- |
| **`serial_status`** | `port`（必填） | 零侵入查询单个串口状态（绝不打开硬件）。返回 `{"port", "exists", "in_use", "connected", "connection_id", "reconnecting", "baudrate", "description", "hwid", "error"}`。 |
| **`serial_connect`** | `port`（必填）, `baudrate=0`, `capture_file=""`, `line_ending="\n"`, `dtr=null`, `rts=null`, `reconnect_grace_s=0.0`, `prompt_pattern=""` | 打开串口并启动后台读线程。`baudrate=0` 用默认 `115200`；`capture_file` 以**追加模式**落盘到 `staging_dir`；`line_ending` 在 U-Boot 下建议设为 `"\r"`；`dtr`/`rts` 在 `open()` 前预置电平；`reconnect_grace_s>0` 容忍板卡硬重启导致 USB-UART 短暂重枚举。返回 `"Connected: serial://{port}"`。 |
| **`serial_disconnect`** | `connection_id=""` | 关闭串口连接并释放端口。 |
| **`serial_execute`** | `connection_id=""`, `command=""`, `timeout_s=30.0`, `prompt_pattern=""`, `strip_ansi=true` | 稳定提示符下执行命令：发送前自动清残留 RX、追加 `line_ending`、剥离回显与 ANSI 转义码、等待提示符（默认 `.*[#$>]\s*$`）。返回 `{"output", "timed_out", "duration_ms"}`。 |
| **`serial_expect_send`** | `connection_id=""`, `pre_pattern=""`, `send_data=""`, `post_pattern=""`, `timeout_s=10.0`, `legacy_match=false`, `append_line_ending=false` | **“等前置提示 → 发送 → 等后置响应”三步合一**。`pre_pattern`/`post_pattern` 均支持子串、`re:<正则>` 或列表多分支 `expect_any`（最早命中胜出，如 `["=>", "login:", "Kernel panic"]`）。默认丢弃发送前残留与命令回显；`output` 始终保留过程日志（尾部上限 64 KB）。返回 `{"pre_matched", "post_matched", "matched_text", "matched_index", "pre_matched_*", "post_matched_*", "output", "output_truncated", "timed_out", "ignored_stale_bytes", "ignored_echo_bytes", "matched_after_send"}`。 |
| **`serial_send`** | `connection_id=""`, `data=""`, `timeout_s=null` | 原样写入字节（支持 `\xNN`，如 `"\x03"` 发 Ctrl+C），**不追加换行、不等待响应**。返回 `"Sent {n} bytes"`。 |
| **`serial_read`** | `connection_id=""`, `timeout_s=5.0`, `idle_timeout_s=0.05`, `peek=false` | 读取接收缓冲；`idle_timeout_s` 为首批字节后的静默合并窗口（防碎行）；`peek=true` 仅窥视不清空缓冲。无数据时返回 `"(no data)"`。 |
| **`serial_set_baud`** | `connection_id=""`, `baudrate=0`（必填正整数） | 不重连就地切换打开串口的波特率，保持 `capture_file` 不断档与 `connection_id` 有效。 |

---

### 3.4 板卡扩展插件 `sc_board`（5 个）

位于 `extensions/sc_board`，随 `plugin_scan_path` 自动加载。

| 工具 | 参数（带默认） | 说明与关键返回值 |
| :--- | :--- | :--- |
| **`tftp_control`** | `action`（必填: `start`/`stop`/`status`）, `directory=""` | 启停/查询 TFTP 服务。默认 `config.tftp_backend="builtin"`（纯 Python 内置，零依赖），可选 `"tftpd32"`（外置 `tftpd32.exe`）；监听 `config.tftp_port`（默认 69）；`directory` 限 `staging_dir` 内，留空使用 `staging_dir`。返回 `{"running", "backend", "port", "tftp_dir", "port_69_bound", "owned_by_server", "local_ips"}`。 |
| **`poe_control`** | `action`（必填: `status`/`on`/`off`/`cycle`/`linkrate`）, `ports=null`, `serial=""`, `ip=""` | 控制/查询 TP-LINK TL-SG2206LP 交换机（仅 1–4 口可上下电/重启，5–6 口为上联口仅查链路与速率）。支持按 `ports`（如 `[1,2]`/`"1,2"`/`1`）或配置映射中的 `serial`/`ip` 定位。返回 `{"ports", "mappings", "global_power"}`。 |
| **`tunnel_control`** | `action`（必填: `start`/`stop`/`status`）, `password=""` | 启停/查询到构建机的 SSH 反向隧道（规则取自 `config.tunnel_forwards`，支持密码或 `server_key_path`，密码仅驻内存）。返回 `{"transport_active", "forwards", "reconnect_count"}`。 |
| **`file_pull`** | `source_path`（必填）, `password=""`, `local_name=""` | 从构建机拉取固件/产物到 `staging_dir`（原子 `.part` 替换，复用 `server_host`/`server_user`/`server_port`/`server_key_path`）。返回 `{"size", "md5", "sha256", "local_path"}`。 |
| **`file_get`** | `filename`（必填）, `max_bytes=67108864`, `offset=0`, `tail_bytes=0` | 读取 `staging_dir` 文件并以 **base64** 返回（适合二进制固件传输或字节级增量续读；`offset` 与 `tail_bytes` 互斥）。返回 `{"content_b64", "size", "total_size", "offset", "next_offset", "truncated", "reset"}`。 |

---

## 4. 高频实战调用序列

### A. 固件刷机标准流（TFTP + U-Boot）
```text
1. host_status(target_host="<board_ip>")   → 查空闲串口与面向板卡的 serverip（preferred_ip）
2. file_pull(source_path="...")            → （可选）从构建机拉取固件到 staging_dir
3. tftp_control(action="start")            → 启动内置 TFTP，确认 tftp_dir 与本机 IP
4. serial_connect(port="COM3", line_ending="\r", capture_file="logs/flash.log")
5. serial_expect_send(pre_pattern="Hit any key", send_data=" ", post_pattern="=>", timeout_s=15)
6. serial_set_baud(baudrate=921600)        → （可选）板端切高速后就地改主机端速率
7. serial_expect_send(send_data="tftpboot ...", append_line_ending=true, post_pattern=["=>", "Kernel panic"], timeout_s=120)
8. serial_execute(command="uname -a")      → 进系统后验证版本（自动剥回显与 ANSI）
9. serial_disconnect() → tftp_control(action="stop")
```

### B. PoE 硬重启 + 串口不断档采集
```text
1. host_status()                           → 确认串口与 PoE 口映射关系
2. serial_connect(port="COM3", capture_file="logs/boot.log", reconnect_grace_s=10.0)
3. poe_control(action="cycle", serial="COM3")
4. serial_expect_send(post_pattern=["Hit any key", "login:", "Kernel panic"], timeout_s=60)
```

### C. 宿主机只读排障（代码 + 大日志 + 进程）
```text
1. host_list_directory()                   → 默认浏览 project_dir（未配置时为 staging_dir）
2. host_search_content(query="ERROR|panic", is_regex=true, path="<log_path>")
3. host_read_file(path="<log_path>", tail=100)
4. host_list_processes(name_filter="python")
```

---

## 5. 服务端部署、公网桥接与连接排障

### 5.1 服务端核心配置（`config/mcp-server.config.json`）

完整字段说明见 [usage.md](usage.md)。日常启动直接打开 GUI（或运行 `python -m mcp_tools.server`，单机单实例）；通过 Inno Setup 安装包部署时，`staging_dir` 与 `tftpd32_dir` 会自动同步为安装目录下的 `files` 与 `tftpd32`。

```json
{
  "port": 3456,
  "token": "",
  "project_dir": "",
  "staging_dir": "D:\\ica-mcp\\files",
  "readonly_allowed_dirs": [],
  "tftp_backend": "builtin",
  "relay_enabled": true,
  "relay_worker_url": "wss://<worker域名>/device/connect",
  "relay_token": "<从 /admin 后台获取的设备 Token>",
  "relay_name": "a003721"
}
```

- `relay_worker_url` / `relay_token` / `relay_name` 同时兼容别名 `worker_ws_url` / `device_token` / `device_id`；`staging_dir` 兼容旧键 `work_dir`。
- `relay_name`（GUI 显示 **设备 ID**）决定客户端显示的 MCP 服务名 **`Ica-mcp-<deviceId>`**（留空为 `Ica-mcp-default`）。

### 5.2 两种接入方式速查

| 场景 | 客户端 MCP URL | 鉴权方式 |
| :--- | :--- | :--- |
| **公网桥接（推荐，跨网免端口映射）** | `https://<worker域名>/d/<deviceId>/mcp`（`deviceId` 为空或 `default` 时为 `https://<worker域名>/mcp`） | **OAuth 2.1**（PKCE `S256` + 管理密码 + 2FA TOTP；支持 RFC 9728 / RFC 8414 / DCR / CIMD 自动发现） |
| **局域网直连** | `http://<TestPC_IP>:3456/mcp` | `token` 非空时带请求头 `X-MCP-Token: <token>`；为空则不鉴权 |

- **健康检查**：`https://<worker域名>/health?deviceId=<deviceId>`（`"bridgeOnline": true` 表示在线）。
- **设备与 Token 管理后台**：`https://<worker域名>/admin`（可在网页直接新增/重置设备 Token、查看在线状态、吊销授权）。
- **GUI 实时推导**：打开 GUI「帮助」页可查看按当前设置自动生成的公网 URL、OAuth 端点并一键复制。
- **手动填写 OAuth 的客户端**：`Authorization URL = https://<worker域名>/authorize`、`Token URL = https://<worker域名>/token`、`Scope = mcp:tools offline_access`。
- **Gemini CLI 示例**（`~/.gemini/settings.json`）：
  ```json
  {
    "mcpServers": {
      "ica-a003721": {
        "httpUrl": "https://<worker域名>/d/a003721/mcp",
        "oauth": { "enabled": true }
      }
    }
  }
  ```

### 5.3 连接与调用排障

| 现象 | 常见原因 | 处理方法 |
| :--- | :--- | :--- |
| 同步后看到 `read_file`/`write_file`/`start_process` 而非 `host_*`/`serial_*` | 同一个 `deviceId` 连着 Desktop Commander bridge，而非 `ica-mcp-server` | 在 `/admin` 为 `ica-mcp-server` 分配独立 `deviceId`（如 `ica-a003721`），或先停掉旧 bridge 再重连并刷新工具列表 |
| 公网 `/mcp` 或 `/d/<id>/mcp` 返回 `401` | OAuth 授权过期或被吊销 | 在客户端重新发起 OAuth 登录授权 |
| 本地日志报 `401` 连不上 `/device/connect` | 本机 `relay_token` 与 `/admin` 后台不一致 | 在 `/admin` 重置设备 Token 并同步更新 GUI「设备 Token」 |
| 调用返回 `-32001`（Bridge offline） | Test PC 未启动桥接或 `relay_name` 拼写不匹配 | 打开 `/health?deviceId=<deviceId>` 确认 `bridgeOnline: true` |
| 局域网返回 `{"error":"unauthorized"}` | 请求头 `X-MCP-Token` 缺失或与 `token` 不一致 | 核对客户端 Header 与 GUI「本地鉴权 Token」 |
| 连上但缺少 `tftp_control`/`poe_control` 等 5 个工具 | `extensions/sc_board` 插件未加载 | 检查 `plugin_scan_path` 与启动日志的 plugin 注册信息 |

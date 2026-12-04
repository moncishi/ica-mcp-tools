# 业务逻辑设计文档 — ICA MCP Tools

本文档定义本项目的**端到端业务目标、核心业务流、各子系统行为契约、边界约束与迭代路线**。

- **权威定位**：业务逻辑与设计取舍的唯一权威文档
- **配套文档**：架构与模块职责见 [architecture.md](./architecture.md)；当前工具参数见 [MCP-TOOLS.md](../MCP-TOOLS.md)
- **状态标注约定**：文中按 **P0 → P1 → P2** 规划的设计契约均已落地，当前内容全部为**已实现基线**。

---

## 1. 业务目标与运行模型

### 1.1 核心目标

在物理连接嵌入式开发板（DUT）的 **Test PC（主要是 Windows）** 上运行单实例 FastMCP（`streamable-http`）服务，让远端 AI Agent（Claude / Copilot / Devin CLI 等）能够独立完成完整业务闭环：

```text
远端 AI Agent (局域网直连 或 经 Cloudflare Worker 公网中转)
   │  Header: X-TestPC (路由目标 PC), X-Client-ID (标识操作方)
   ▼
Test PC (单实例 MCP 服务 + 本地 GUI 控制台)
   ├── 1. 环境自发现 ──► 枚举可用串口 + 探测本机面向 DUT 的 IP
   ├── 2. 固件与服务 ──► 从构建机拉取固件到 staging_dir + 启动 TFTP / 反向隧道
   ├── 3. 串口刷机/测试 ──► 进 U-Boot 刷机、在线改波特率、命令测试、交互留档
   ├── 4. SSH 验证/测试 ──► 进系统后命令测试、持久交互 Shell、staging_dir 内文件收发
   └── 5. 日志与实时监控 ──► 同实例同连接单文件交互归档 + GUI 实时数据流/审计面板
```

### 1.2 部署前提与约束

| 维度 | 业务约定 |
| --- | --- |
| **网络场景** | 以纯本地/内网直连为主；公网中转按需启用，严格通过 Header `X-TestPC`（1–64 位 `[A-Za-z0-9_-]`，空则回落 `default`）路由到目标 Test PC |
| **服务实例** | 单机单实例（端口探测防重入）；一般情况下同一时刻只有一个 Agent 操作一台 Test PC |
| **多板卡区分** | 一台 Test PC 可同时接多块同一项目的板卡，按**串口号**与**板卡 IP** 区分；共用同一套构建服务器配置（`server_host`）与 `staging_dir` |
| **安全边界** | 入库 `config/mcp-server.config.json` 仅放占位符；所有文件类工具（含 `ssh_upload`/`ssh_download`、`capture_file`、`file_pull`、`file_get`、`tftp_control`）严格限制在 `staging_dir` 内，拒绝 `..` 穿越与外部绝对路径 |

---

## 2. 端到端标准业务流程

### 2.1 流程 A：远程无人值守刷机（从零开始）

```text
1. [环境自发现]
   host_status(target_host=...)    ──► 一次调用拿齐串口列表(无硬件开关)、活跃会话、本机 IP 与 staging_dir

2. [准备固件与 TFTP]
   file_pull(source_path, ...)     ──► 从构建机拉取固件到 staging_dir（原子落盘，校验 sha256）
   tftp_control(action="start")    ──► 按 tftp_backend 启动内置或 tftpd32 TFTP 服务，返回目录与本机 IP
   poe_control(action="cycle", …)  ──► 可选：按映射的串口或板卡 IP 断电再上电，配合串口抓 U-Boot 窗口

3. [串口进 U-Boot 刷机]
   serial_connect(port, baudrate, line_ending="\r", capture_file="logs/flash.log")   # 必须先连串口再触发重启，否则错过 autoboot 窗口
   serial_execute(command="reboot")                     # 触发板卡重启（系统已运行时）；或由人工/外部电源上电
   serial_expect_send(pre_pattern="Hit any key", send_data=" ", post_pattern="=>")
   # 如需切高速（不断会话/不断采），顺序必须是：板端 → 主机端 → 回车
   serial_expect_send(send_data="setenv baudrate 921600\r", post_pattern="press ENTER")
   serial_set_baud(baudrate=921600)
   serial_expect_send(send_data="\r", post_pattern="=>")
   serial_expect_send(send_data="setenv serverip ...\r", post_pattern="=>")
   serial_expect_send(send_data="tftp ...; run upgrade\r", post_pattern="=>", timeout_s=300)
   # 必须校验 output 中的实际刷机日志，而非只看是否回到 "=>"

4. [系统启动与 SSH 验证]
   ssh_connect(host, username, password / private_key)
   ssh_execute(command="uname -a; cat /etc/version")    # 单次精确退出码验证
   ssh_shell_* (...)                                    # 或开启持久交互会话做连续调试
```

### 2.2 流程 B：系统内命令测试与排障

- **串口通道**：进入系统提示符后，优先使用 `serial_execute`（自动应用连接级 `line_ending`，剥离命令回显并返回干净输出）进行命令测试；需要按键打断或等特定异步标志时使用 `serial_expect_send`。
- **SSH 通道**：
  - 自动化用例断言（依赖精确 `exit_code` 与 `[stderr]` 隔离）：用 `ssh_execute`。
  - 连续上下文操作（`cd`、环境变量、`export`、交互式 CLI）：用持久交互 Shell 会话。
- **排障回溯**：实时在 GUI 面板查看某个串口/SSH 的交互数据流及 Agent 操作审计；远程 Agent 通过 `file_get(filename, tail_bytes=...)` 增量拉取日志，无需整文件传输。

---

## 3. 分模块业务设计契约

### 3.1 环境自发现与中转路由（P0 已落地）

#### （1）统一环境自发现工具 `host_status`
将串口枚举、活跃连接与本机 IP 探测合并为**单次调用**（减少 Agent 工具选择与调用轮次）：
- **入参**：可选 `target_host: str = ""`（如板卡 IP 或网关）。
- **核心规则**：
  - **串口枚举（零复位风险）**：只做操作系统串口枚举与服务端内存注册表 `_connections` 查询，**绝不调用 `serial.Serial(port)` 打开硬件**，彻底避免触发 DTR/RTS 电平跳变导致开发板复位；
  - **网络探测**：列出 Test PC 活跃网卡 IPv4 地址，过滤回环地址（`127.0.0.0/8`）与链路本地地址（`169.254.0.0/16`）；当传入 `target_host` 时，额外通过 UDP socket 路由探测直接给出面向该目标的精确出站 IP（`preferred_ip`），供 U-Boot `setenv serverip` 使用；
  - **工作区与会话**：同时返回当前活跃连接列表与 `staging_dir`。
  - **探测失败不报错**：`target_host` 无法解析/无路由时，`preferred_ip` 为 `null` 并附 `probe_error` 字符串，其余字段照常返回。
  - **旧工具处理**：`host_status` 上线后**删除** `serial_list_ports`（及同类 `network_info`，若存在），同步更新 `MCP-TOOLS.md`。
- **返回结构**：
  ```json
  {
    "serial_ports": [
      {"port": "COM3", "description": "USB-SERIAL CH340", "hwid": "...", "connected": true, "connection_id": "serial://COM3"}
    ],
    "connections": ["serial://COM3", "ssh://192.168.1.1:22"],
    "network": {
      "interfaces": [{"name": "Ethernet", "ip": "192.168.1.10"}],
      "preferred_ip": "192.168.1.10"
    },
    "staging_dir": "D:\\ica-mcp",
    "poe": {"enabled": false}
  }
  ```
  （当 `poe_enabled=true` 时，`poe` 附带 `host` 与 `ports` 映射列表，对应 `serial_ports` 项附带 `poe_port` / `board_ip`。）

#### （2）`X-TestPC` 与 `X-Client-ID` 规则
- **路由严格化**：Worker 与 `AppConfig.relay_name` 统一严格校验 `1–64` 位 `[A-Za-z0-9_-]`，仅以 `X-TestPC` 作为路由标识（空值映射为 `default`）。
- **`relay_client` 路径透传**：转发本地 FastMCP 时保留 Worker 传入的 `path` 与 query 参数（校验防止 scheme/netloc 注入）。
- **`X-Client-ID` 审计**：
  - **P0（已实现）**：HTTP 中间件提取请求头 `X-Client-ID`（缺省统一记为 `anonymous`），在工具调用日志中记录 `client=<id> tool=<name>`。
  - **P2（已实现）**：已接入统一审计事件流（`<instance>_audit.log`），敏感字段掩码为 `***`，并在 GUI 显示最近操作方与审计视图（见 3.5）。

---

### 3.2 固件拉取、TFTP 与反向隧道（P0 已落地）

#### （1）构建服务器配置与工具协同
- **配置扩展**：`AppConfig` 增加 `server_port: int = 22`（解决硬编码 22 端口问题）与可选 `server_key_path: str = ""`（支持免密私钥；未配置或传入密码时走密码认证）。
- **`file_pull`**：增加 `server_user` 非空校验；继续保持同卷 `.part` 临时文件 + `os.replace()` 原子落盘到 `staging_dir`，防止 TFTP 发出半成品固件。
- **`ssh_relay_upload`**：`source_host`、`source_username` 改为可选参数，未传时默认回退使用 `config.server_host`、`config.server_user`（端口默认回退 `config.server_port`）。

#### （2）TFTP 服务（`tftpd32` + 纯 Python 内置双轨过渡）
配置增加 `tftp_backend: "tftpd32" | "builtin"`（默认 `"tftpd32"` 保兼容）与 `tftp_port: int = 69`（GUI 同步暴露下拉选择，服务端根据配置切换实现并在切换时清理原后端）：
1. **外置 `tftpd32.exe`（已保留与修复）**：前置 exe/ini 存在性校验、无 BOM 系统 ANSI 写 `Tftpd32.ini` 加锁防乱码与并发覆盖、`psutil` 按 PID 区分归属并托管真实目录、`lifespan` shutdown 清理。
2. **纯 Python 内置 TFTP（`builtin`，适配 MIT `sirMackk/py3tftp` → `extensions/sc_board/py3tftp/` + `builtin_tftp.py`）**：
   - 基于 `asyncio.DatagramProtocol` 实现 RRQ / WRQ / OACK（`blksize` / `tsize` / `timeout` / `windowsize`），无外部 `tftpd32.exe` 依赖与中文路径 INI 编码问题；
   - **安全与 Bug 加固**：强制把请求文件名限制在启动传入的显式 `root_dir`（`resolve()` + `commonpath` 校验，拒绝 `..` 与越界绝对路径）；补齐异常/ERR/关闭时文件句柄释放；修复 WRQ EOF 判断（按净荷 `len(packet.data) < blksize` 而非含头部长度）；兼容大写 option 与畸形报文容错；
   - **生命周期绑定**：MCP 服务退出（`lifespan` shutdown）与 GUI 关闭时同步清理内置 TFTP 与 `_tunnel` 进程/Socket。

#### （3）日志文件读取 `file_get` 与死代码清理
- **删除 `file_transfer.py`**：移除未接入 MCP 且效率极低的串口 base64 文件传输模块及其附属接口。
- **`file_get` 增量/尾部读取**：保留 `staging_dir` 边界校验与 `max_bytes` 保护，新增可选 `offset: int = 0` 与 `tail_bytes: int = 0` 参数：
  - `tail_bytes > 0`：只读取文件末尾 `tail_bytes` 字节（适合刷机/压测大日志排障）；
  - `offset > 0`：从指定偏移继续增量读取（配合返回的 `next_offset` / `total_size` 实现断点续读）。
  - **互斥与边界**：`offset` 与 `tail_bytes` 同时 `> 0` 报参数错误；`offset > total_size`（文件被重建/截断）时从 0 开始读并返回 `reset: true`；单次读取量始终受 `max_bytes` 上限约束，`next_offset = 起始偏移 + 实际读取字节数`。

---

### 3.3 串口引擎：U-Boot 刷机与命令测试（P0 已落地）

#### （1）已固化的基础契约（继续保持）
- **严格 post 匹配防假完成**：`serial_expect_send` 默认丢弃发送前残留缓冲（`ignored_stale_bytes`）并吸收命令回显行（`ignored_echo_bytes`）；`matched_after_send: true` 才证明匹配发生在发送之后。`send_data=""` 保留全缓冲等待；`legacy_match=True` 作为兼容逃生阀。
- **在线改波特率**：`serial_set_baud` 就地改速，保持 `connection_id` 与追加模式的 `capture_file` 句柄不断档；同端口重复 `serial_connect` 自动先断旧会话；重连未传 `capture_file` 时返回 Warning。
- **提示符正则**：默认保持无锚定 `.*[#$>]\s*$`，防止多行输出在第一行被误截断。
- **行尾归一**：接收方向 `\r\n` / `\r` / `\n` 统一归一为 `\n`；`CRLF_GRACE_S = 0.03s`。
- **宽松引用与参数自纠**：`connection_id` 支持完整 URI / 端口名 / 单串口省略；参数校验错误附带参数表提示。

#### （2）`serial_expect_send` 输出完整性与回显防误判
1. **保留过程输出（不吞报错日志）**：
   - 在等待 `post_pattern` 期间，将匹配之前消费掉的所有文本收集起来，一并作为 `output` 字段返回（设安全截断上限，如保留尾部 64KB 并标记 `output_truncated: bool`）。
   - **`output` 范围**：从吸收命令回显之后开始，到匹配结束为止（**含**匹配文本）；不含 `ignored_stale_bytes` / `ignored_echo_bytes` 部分。
   - **超时同样返回**：`post_pattern` 超时时必须返回已收集的 `output`（这是最需要看日志的场景）。
   - 调用方不再只看到一个 `"=>"`，而是能直接看到 `tftp` 进度、`Retry count exceeded`、`Wrong Image Format` 等真实输出。
2. **区分阶段匹配字段**：
   - 保留 `matched_text` 兼容性的同时，明确区分/记录 `pre_matched_text` 与 `post_matched_text`（`post_pattern` 超时时 `post_matched_text` 为空，不被 `pre` 阶段内容污染）。
3. **修复 `_skip_echo` 空格竞态**：
   - 对齐 `_execute_sync` 的修复经验：`_skip_echo` 比对回显行时允许剥离前导空白（应对提示符尾随空格晚到落入下一条命令前的竞态）；
   - 当设备在同一行输出「提示符 + 命令回显」（如 `=> run upgrade`）时，允许剥离当前提示符前缀后再校验是否为命令回显，防止回显行漏网触发假完成。

#### （3）开放 `serial_execute` 并兑现 `line_ending`
- **暴露工具 `serial_execute`**：为 `SerialConnection.execute()` 补上 `async with conn._lock:` 并注册为 MCP 工具，专门服务进系统或稳定提示符下的**命令测试**场景：
  - 自动在命令末尾追加 `serial_connect` 配置的 `line_ending`（默认 `\n`，U-Boot 传 `\r`）；
  - 自动剥离命令回显与结尾提示符，返回干净的命令输出与 `timed_out` 状态。
- **`serial_expect_send` 行尾可选**：默认保持原样发送 `send_data`（保护发送 `" "` 打断 autoboot 等非命令按键场景），可选支持参数 `append_line_ending: bool = False`。

#### （4）跨行匹配、线程安全与硬件防误复位
- **跨行正则优化**：`_expect_raw` 不再每轮无条件清空所有完整行，改为在有界窗口（受 `serial_rx_max_mb` 控制）内保留最近文本（同时记录已送入 `output` 的部分），使单行内匹配与合理跨行正则（`re:line1\nline2`）都能正常工作；每轮只扫描"新到数据 + 上一轮尾部重叠区"，避免在整窗口上反复全量正则扫描造成 CPU 开销。
- **句柄线程互斥**：`set_baud` 与后台 `_reader_loop`、`_capture_fh` 生命周期之间增加线程锁保护；`disconnect` 确保读线程已安全退出或加锁关闭文件句柄。
- **`serial_status` 免复位检查**：任何情况下都**不调用 `serial.Serial(port)` 开关口**——先查 `_connections`，已被当前服务打开则返回内部连接状态；未打开则仅返回系统枚举信息（存在性、描述、hwid，即 `host_status` 的单口版）。
- **`serial_connect` 信号控制与重启容忍**：
  - 增加可选 `dtr: bool | None = None`、`rts: bool | None = None`，允许打开串口时固定电平，防止硬件流控引脚触发板卡意外复位或进入下载模式；
    - **实现要求**：pyserial 在 `open()` 瞬间即驱动 DTR/RTS，打开后再设置为时已晚。必须先构造 `serial.Serial()`（不传 `port`），设置 `port`/`baudrate`/`dtr`/`rts` 后再调用 `open()`；传 `None` 保持驱动默认行为。
  - 针对板卡硬重启导致的 USB-UART 短暂重枚举（1–3 秒），增加可选 `reconnect_grace_s: float = 0.0`（`0` = 现有行为，立即标记断开），宽限期内按**同一端口名**尝试重开并续写同一会话（同一 `connection_id` 与 `capture_file` 句柄），超时未恢复再标记 `connection_lost`；
    - 宽限期内到达的工具调用**不阻塞等待**，直接返回 `reconnecting` 状态错误，由调用方自行重试。

---

### 3.4 SSH 验证、持久交互会话与路径安全（P1 已落地）

#### （1）双模式执行架构（方案 A）
同时保留两套互补机制，兼顾自动化断言准确性与交互连续性：
1. **无状态单次命令 `ssh_execute`（保留现有）**：
   - 底层使用 `exec_command`，每次独立通道执行；
   - 保证精确返回 `exit_code`、`[stderr]` 与 `timed_out`，用于命令测试结果断言。
2. **持久化交互 Shell 会话（`ssh_shell_open` / `ssh_shell_exec` / `ssh_shell_send` / `ssh_shell_close`）**：
   - 底层基于 `paramiko` `invoke_shell()` 打开长生命周期 PTY 会话；
   - 默认经唯一完成哨兵识别命令结束并提取 `exit_code`（也支持 `prompt_pattern` 用于交互式 CLI），在关闭前持续保持工作目录（`cd`）、环境变量（`export`）与交互上下文；
   - **P2（已实现）**：交互数据流已同步写入统一交互日志系统（见 3.5）。

#### （2）传输可靠性与 `staging_dir` 边界 A
- **运行时 SFTP → SCP 回退**：`ssh_upload` / `ssh_download` 当 SFTP 通道在传输途中报错（不仅限 `connect()` 阶段）时，关闭损坏 SFTP 句柄并自动回退到传统 SCP 重试。
- **严格 `staging_dir` 边界 A**：
  - `ssh_upload` 与 `ssh_download` 的 `local_path` 必须通过 `cfg.resolve_in_staging_dir()` 校验（拒绝越界绝对路径与 `..` 穿越）；
  - 校验通过后，`ssh_download` 自动创建所需父目录，并**严格写入调用方指定的精确 `filepath`**（不额外套临时目录或改写文件名）。

#### （3）连接健壮性与 CLI 对齐
- `ssh_connect` 暴露 `private_key` 参数（支持密钥登录板卡）；对同一 `ssh://{host}:{port}` 重连时同步 `await` 断开旧连接后再覆盖；
- `ssh_disconnect` 用 `try ... finally` 确保清除注册表；`ssh_execute` 遇到连接/通道断开时抛出 `ToolError` 并自动移除死连接；
- `mcp_board.py` 补齐 `host-status`、`serial`（`status` / `expect-send` / `execute` / `set-baud`）、`ssh`（`shell-*` / `relay-upload`）与 `sc` 子命令，修复 SSE 多行/`data:` 解析，并在 MCP 返回 `isError: true` 时以非 0 状态码退出。

---

### 3.5 连接级交互日志、数据流回溯与 GUI 运维（P2 已落地）

#### （1）统一交互日志与“同实例同连接单文件”策略
为满足 **UI 实时查看数据流** 与 **事后按连接完整回溯** 的需求，建立统一的连接级日志记录机制（[interaction_log.py](../src/mcp_tools/shared/interaction_log.py)）：

1. **记录范围**：
   - **串口通道**：所有 `TX`（下发命令/字节）与按行拼装的 `RX`（设备输出）流；
   - **SSH 通道**：`ssh_execute` 下发的命令、输出、退出码，以及持久交互 Shell 会话的双向输入输出；
   - **扩展预留**：日志事件接口抽象 `protocol` 字段（`"serial" | "ssh" | "telnet" | ...`），后续引入新通道可直接复用；
   - **Agent 操作审计**：记录每次 MCP 工具调用的时间、`X-Client-ID`、工具名、连接 ID 及**脱敏后**的参数（所有键名含 `password`、`token`、`secret`、`private_key`、`api_key` 的值均掩码为 `***`）。注：串口原始下发文本 `serial_send` / `serial_expect_send` 中的纯文本无法自动识别掩码，仍原样记录。
   - **GUI 状态探测降噪**：GUI 每 2 秒轮询 `tftp_control` / `tunnel_control` 的 `{"action": "status"}` 时携带 `X-Client-ID: _gui_probe`；仅当同时满足该标识、上述只读状态工具且参数严格为 `{"action": "status"}` 时，服务端才跳过 `MCP tool call` INFO 日志与 `<instance>_audit.log` 写入，防止轮询刷屏与冲刷「最近操作方」；其余任意工具或写动作（即使携带同一请求头）仍强制记入日志与审计。

2. **同实例同连接单文件落盘与轮转规则**：
   - **归档路径**：位于 `staging_dir/logs/` 下，每次服务 `lifespan` 启动时生成一次实例标识（`YYYYMMDD_HHMMSS_<pid>`）。
   - **单文件映射**：在同一个服务实例生命周期内，**同一个连接标识**（归一化 `connection_id`，如 `serial_COM3`、`ssh_192.168.1.1_22`）对应**唯一一份归档日志文件**（例如 `<instance>_serial_COM3.log`），审计流写入 `<instance>_audit.log`。
   - **大小上限轮转**：单文件默认上限 `50 MB`，最多保留 `5` 份历史滚动文件（`.1`–`.5`），防止 921600 高波特率长期刷屏撑爆磁盘。
   - **追加续写**：同一连接在当前服务实例内发生重连、修改波特率（`serial_set_baud`）或交替使用 `ssh_execute` 与持久 Shell 时，均按时间线**追加写入同一份文件**，并写入生命周期分割标记（如 `[SERIAL EVENT] connected / baud=921600 / reconnected / disconnected`）。
   - **与 `capture_file` 的关系**：若在 `serial_connect` 显式传入 `capture_file`，`capture_file` 继续保持**纯原始字节镜像**（不掺杂时间戳/审计标签），系统归档日志与之并行不互斥。

#### （2）GUI 控制台与优雅停服
1. **三分页布局、实时流与审计面板**：
   - GUI 划分为「`控制台`」、「`设置`」、「`帮助`」三个分页：`控制台` 专注运行状态（服务/端口/TFTP/隧道/串口/PoE 开关摘要）、启停控制与深色实时日志区（可在「`服务日志 (stdout)`」、「`Agent 审计`」与当前实例各连接流间实时切换，显示最近操作方 `X-Client-ID`）；`设置` 分页将全部配置按 4 个功能组分类呈现（含 `1-4` 口 PoE 串口下拉/IP 映射与底部固定保存栏）。
   - 采用主线程只读快照（`_runtime_snapshot`）+ 本地文件增量轮询（`read_log_incremental`），所有 `Tk` 组件与 `StringVar` 读写只在主线程执行（彻底修复 `_status_loop` 跨线程读 `StringVar` 问题）。
2. **配置保存自动联动**：
   - GUI 保存配置时，同步 `relay_local_token` 为 `token`，且当 `relay_local_url` 指向本机（`localhost` / `127.0.0.1`）时自动将端口对齐 `port`（指向远端代理地址时保持原 URL 不动）。
3. **优雅停服**：
   - Windows 下子进程以独立进程组启动（`CREATE_NEW_PROCESS_GROUP`），停止时优先发 `CTRL_BREAK_EVENT`（POSIX 发 `SIGTERM`）触发 FastMCP `lifespan` 关闭所有串口、SSH、反向隧道和 `tftpd32.exe`；仅在等待 5 秒超时后执行 `kill()` 兜底。

---

## 4. 实施优先级路线图

| 期次 | 范围 | 核心交付目标 |
| --- | --- | --- |
| **P0（已落地）** | 阶段一～三 | `host_status`（串口枚举+本机 IP+活跃会话，删除 `serial_list_ports`）、`relay_client` 透传 `path`、`X-Client-ID` 日志行、`lifespan` 退出清理插件资源；构建机 `server_port`/复用配置；`tftpd32` 前置校验/ANSI 编码/真实状态/退出清理；删 `file_transfer.py`、`file_get` 增量读；`serial_expect_send` 不吞输出 + `_skip_echo` 修复 + `serial_execute` 暴露 + `set_baud` 线程安全 + DTR/RTS 控制与重启容忍 |
| **P1（已落地）** | 阶段四 | SSH 双模式（保留 `ssh_execute` + 新增 `ssh_shell_*` 持久 PTY 会话）；SFTP 失败运行时回退 SCP；`ssh_upload`/`ssh_download` 严格 `staging_dir` 边界 A；`private_key` 暴露与死连接清理；`mcp_board.py` CLI 补全与 `isError` 退出码 |
| **P2（已落地）** | 阶段五 & 交互日志 | 统一交互日志（Serial/SSH/Audit + `X-Client-ID` + 同实例同连接单文件 + 50MB 轮转）；GUI 实时数据流面板、保存配置联动 `relay_local_*`、线程安全修复与优雅停服 |

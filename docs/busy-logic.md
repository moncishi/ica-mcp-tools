# 业务逻辑 — ICA MCP Tools

本项目实现什么、关键行为契约、以及围绕板卡调试/刷机场景做出的设计取舍。

- 权威：业务行为与设计取舍；更新时机：相关变更时
- 架构与模块职责见 [architecture.md](./architecture.md)；每个工具的参数级细节见根目录 `MCP-TOOLS.md`

## 业务范围

- **远程板卡调试与刷机自动化**：SSH 与串口两条通道，连接、执行命令、传输文件；刷机数据通路为 `file_pull`（构建服务器 → `work_dir`）+ `tftp_control`（板卡从 TFTP 拉固件）+ `tunnel_control`（反向隧道）。
- **本地控制台**（GUI）：启停服务、改配置、状态面板；帮助页显示版本号/发布时间。
- **插件扩展**：`extensions/` 下自动发现工具集（`sc_board` 为自带插件）。

## 串口交互的行为契约（刷机场景）

U-Boot 交互的固定形态是"expect → send → expect"三步一组。围绕这个形态有三条行为契约，均为踩坑后固化，改动前须评估刷机脚本兼容性。

### 1. post 匹配必须只认"发送之后的新数据"

- **为什么**：`post_pattern` 若命中发送前的残留缓冲或命令回显本身（如发送 `=> run upgrade_all` 后 `post_pattern` 命中回显里的 `=>`），会返回"完成"而板子才刚开始干活——脚本跳步、把半成品当成功，刷机场景下有断电损坏风险。假完成是本项目最高优先级的正确性问题。
- **现状行为**（`serial_expect_send` 默认）：
  - 发送前丢弃残留缓冲（计数 `ignored_stale_bytes`）；命令回显行逐行吸收（计数 `ignored_echo_bytes`，不回显的设备最多探测 `ECHO_PROBE_S`=0.25s）；
  - `matched_after_send: true` 是"设备在命令之后产生了该标志"的唯一可信判据；
  - `send_data=""`（纯等待）保留全缓冲匹配语义，保护"先 `serial_send` 再等响应"的两阶段流程；
  - `legacy_match: true` 是回退旧行为的逃生阀（一般不用）；
  - 丢弃的字节不会丢失：`capture_file` 全量记录，事后可查。
- 实现与模块职责见 [architecture.md](./architecture.md) 的 Serial 节；测试见 `tests/remote_board/test_serial_expect.py`（含假完成回归用例）。

### 2. 换波特率用 `serial_set_baud`，不要断开重连

- **为什么**：固件不同阶段速率不同（如 115200 → 921600），必须换速。断开重连 = capture 时间线断档 + 得先想出连接 ID。
- **现状行为**：`serial_set_baud` 就地改速（pyserial 重配置端口），capture 句柄不变 = 零断档；`connection_id` 不含波特率（`serial://COM3`），改速后依然有效。
- 配套语义：`capture_file` 是**追加模式**，重连传同一路径即续写同一条时间线；重连忘传 `capture_file` 时返回值附带 Warning（不静默停采）；同一端口重复 `serial_connect` 自动先断旧会话（Windows 端口独占）。

### 3. agent 一次就能做对：宽松引用 + 报错自带答案

- **为什么**：调用方（人或 agent）的心智模型是"那个 COM 口"，不是 URI；参数名拼错后只给 pydantic 长报错会逼出多轮试错。
- **现状行为**：
  - `connection_id` 接受完整 ID（`serial://COM3`）、端口名（`COM3`，大小写不敏感）、或省略（仅一个串口会话时）；无法唯一确定时错误列出候选连接；
  - 参数名拼错/未知/缺失时，错误末尾附 `Available params for <tool> (* = required): ...`，对插件工具同样生效——外部文档过期也能一次自纠。

## 通用业务规则

- **`work_dir` 边界**：所有文件类工具（`capture_file`、`file_pull` 输出、`file_get` 读取等）的路径锁在 `work_dir` 内，拒绝 `..` 穿越与外部绝对路径——防止误操作主机文件系统。
- **鉴权**：`token` 为空 = 关闭（仅调试）；非空时每个 HTTP 请求强制 `X-MCP-Token`。
- **掉线语义**：串口监控线程每秒探测端口，拔线立即置 `connection_lost` 并在下次操作时报错，不等超时。
- **日志取向**：成功请求不刷屏（access log 只记状态码 ≥ 400），异常与启动/连接事件保留。

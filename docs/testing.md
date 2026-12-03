# 测试文档 — ICA MCP Tools

测试体系：怎么跑、怎么写、mock/E2E 约定。

- 权威：测试体系与约定；更新时机：相关变更时
- 架构见 [architecture.md](./architecture.md)；操作命令与硬约束见根目录 `AGENTS.md`

## 怎么跑

```bash
# 全量
pytest

# 单文件 / 单用例
pytest tests/remote_board/test_ssh.py
pytest tests/remote_board/test_ssh.py -k connect

# 覆盖率
pytest --cov=mcp_tools --cov-report=term-missing

# Lint
ruff check .
```

## 现状与约定

- **279 non-hardware test defs + 22 hardware**（默认 skip，总计 301 静态定义；上次 Linux 实测为 277 中的 275 passed + 2 Windows-only skipped，2026-11-27 在 `test_auth.py` / `test_gui.py` 新增 2 条用例后需运行 `.\winvenv\Scripts\pytest` 复核）across `tests/`, `tests/remote_board/`, `tests/e2e/`
- `pytest-asyncio` with `asyncio_mode = "auto"` — no `@pytest.mark.asyncio` decorator needed (but present in some tests)
- E2E tests (`tests/e2e/`) verify FastMCP 4.x contract: `ToolError` → `isError=True`, stateless multi-call, unknown tool → `NotFoundError`；另含 token/client-id 中间件（`test_auth.py`）、参数提示 middleware（`test_param_hint.py`）与 `sc_board` 插件（`test_sc_board.py`）
- 纯 Python 内置 TFTP 服务与双轨 `tftp_backend` 切换（真实回环 UDP RRQ/WRQ、`blksize`/`tsize`、510 字节 WRQ EOF 边界、目录穿越拒绝、畸形报文容错）见 `tests/test_builtin_tftp.py`
- TP-LINK PoE 交换机控制（`security_encode` 算法校验、回环假交换机 HTTP 交互、`1-4` 口映射按串口/IP 上下电、`5-6` 上联口拒控、`poe_enabled` 门控）见 `tests/test_poe_switch.py`
- Remote board tests mock the transport layer (paramiko, pyserial)；串口新引擎与锁取消/重连容忍见 `test_serial.py` / `test_serial_expect.py` / `test_serial_newlines.py`；SSH 双模式与 `work_dir` 边界见 `test_ssh.py`
- 统一交互日志/审计与 CLI 回归测试见 `tests/test_interaction_log.py`、`tests/test_mcp_board.py`；GUI 纯函数（`relay_local_*` 联动/增量日志流/线程安全快照/优雅停服）见 `tests/test_gui.py`
- **真机 E2E**（唯一例外，默认全 skip）：`tests/e2e/test_hardware.py` 与 `tests/e2e/test_tftp_hardware.py`，标记 `hardware`。
  设置环境变量后才跑真实 SSH / 串口 / TFTP，未设则跳过，不影响常规 `pytest`。
- 新增测试放 `tests/`（单元）或 `tests/remote_board/`、`tests/e2e/`（分层见上）；硬件相关一律 mock 传输层，不接真实设备
- 提交前基线：`pytest` 非硬件用例全绿（22 hardware skipped）+ `ruff check src extensions` 零告警

## 真机 E2E 方案

真机用例分两套，**默认全部 skip**，设环境变量后才连真实设备：

| 文件 | 链路 | 门控变量 |
|------|------|----------|
| `tests/e2e/test_hardware.py` | SSH + 串口 | `E2E_SSH_HOST` / `E2E_SERIAL_PORT` |
| `tests/e2e/test_tftp_hardware.py` | TFTP（tftpd32） | `E2E_TFTP` + `E2E_SSH_HOST`（客户端板卡） |

### 设计原则

1. **默认不跑**：所有用例默认 `skip`，只有设置环境变量才连真机——保证
   CI / 无硬件环境 `pytest` 永远全绿。
2. **门控变量**：
   | 变量 | 含义 | 默认 |
   |------|------|------|
   | `E2E_SSH_HOST` | 目标 IP（空 = 跳过全部 SSH/串口用例） | 空 |
   | `E2E_SSH_USER` | SSH 用户名 | `admin` |
   | `E2E_SSH_PASSWORD` | SSH 密码 | 空 |
   | `E2E_SSH_PORT` | SSH 端口 | `22` |
   | `E2E_SERIAL_PORT` | 串口设备（空 = 跳过全部串口用例） | 空 |
   | `E2E_SERIAL_BAUD` | 波特率 | `9600` |
   | `E2E_TFTP` | 置任意值启用 TFTP 用例 | 空 |
   | `E2E_TFTP_SERVER_IP` | PC 侧 TFTP 服务 IP（默认自动探测） | 自动 |
3. **标记**：`pytestmark = pytest.mark.hardware`（`asyncio_mode="auto"`，无需再加
   `pytest.mark.asyncio`）；`pyproject.toml` 已注册 `hardware` 标记，
   可用 `-m "not hardware"` 显式排除。
4. **唯一性标记**：用例内用时间戳构造唯一文件名/字符串，避免与设备上
   残留历史输出混淆。
5. **不改用户环境**：TFTP 套件启动前**备份真实 `Tftpd32.ini`**，teardown 时
   原样还原；测试产生的文件全部清理。

### 运行方式

```powershell
# SSH + 串口
$env:E2E_SSH_HOST="192.168.1.1"; $env:E2E_SSH_USER="admin"; $env:E2E_SSH_PASSWORD="<pw>"
$env:E2E_SERIAL_PORT="COM20"; $env:E2E_SERIAL_BAUD="9600"
pytest tests/e2e/test_hardware.py -v -s

# TFTP（PC 起 tftpd32，板卡当客户端 GET/PUT）
$env:E2E_TFTP="1"
pytest tests/e2e/test_tftp_hardware.py -v -s
```

### 覆盖矩阵 — SSH + 串口

| 链路 | 用例 | 验证点 |
|------|------|--------|
| SSH | `test_ssh_execute_echo` | 唯一标记回显 |
| SSH | `test_ssh_execute_architecture` | `uname -m`、exit_code=0 |
| SSH | `test_ssh_execute_exit_code` | `exit 3` → exit_code=3 |
| SSH | `test_ssh_execute_stderr_merged` | stdout 与 `[stderr]` 合并 |
| SSH | `test_ssh_execute_large_output_no_deadlock` | **回归 #5**：大输出不死锁 |
| SSH | `test_ssh_upload_download_roundtrip` | SFTP→SCP fallback、字节一致 |
| 串口 | `test_serial_expect_one_prompt` | 提示符匹配 |
| 串口 | `test_serial_expect_send_pre_post` | pre+post 两阶段 |
| 串口 | `test_serial_expect_send_no_pre` | pre 为空（立即发送） |
| 串口 | `test_serial_execute_output` | execute 结果正确 |
| 串口 | `test_serial_execute_command_not_in_output` | **回显剥离** |
| 串口 | `test_serial_execute_stable_over_repeats` | **回归 #13**：连续 5 次不回显污染 |
| 串口 | `test_serial_execute_error_command` | 错误命令 `not found` |
| 串口 | `test_serial_set_baud_roundtrip` | 9600→115200→9600 后可用 |

### 覆盖矩阵 — TFTP（`test_tftp_hardware.py`）

PC（tftpd32 服务 `work_dir`）↔ 板卡（BusyBox `tftp` 客户端）。

| 用例 | 验证点 |
|------|--------|
| `test_tftpd_starts_and_binds_udp69` | 启动后 UDP/69 确实被占用 |
| `test_tftpd_stop_releases_port` | 停止后进程消失、UDP/69 释放 |
| `test_set_directory_writes_root` | ini 写入根目录且**不引入 BOM**、段头可见 |
| `test_tftp_get_small_file_md5` | 板卡 GET 4 KiB，md5 一致 |
| `test_tftp_get_firmware_sized_md5` | 板卡 GET ~1 MiB（固件量级），大小+md5 一致 |
| `test_tftp_get_missing_file_fails` | 取不存在文件必须失败（不静默成功） |
| `test_tftp_put_file` | 板卡 PUT，PC 侧文件内容一致 |
| `test_tftp_get_then_put_roundtrip` | GET→改→PUT 往返 md5 一致 |

> TFTP 的 GET 用板卡 `md5sum` 独立校验，避免"服务端自说自话"。

### 编写真机用例的硬约束（血泪教训）

1. **`read_all` 是 take-and-clear**：只取出当前缓冲区内容，**不是**"读完整个
   响应"。低波特率下它可能只返回 1 个字节（首个字符先到）。要等完整响应
   用 `expect_one` / `expect_send`。
2. **不要在 `expect_send` 前消耗提示符**：若先 `expect_one("#")` 把提示符吃掉，
   随后的 `expect_send(pre_pattern="#")` 永远等不到，`pre_matched=False`，
   并污染后续状态。正确做法是 `send_text("\r")` 让设备**打印新提示符但不去消费**，
   留给 `pre_pattern` 匹配。
3. **串口有真实时序竞态**：提示符尾随空白可能晚到（见 #13）。断言要覆盖
   "重复调用仍稳定"，单次通过不代表没问题。
4. **同步节拍**：操作之间留 `sleep(0.2~1.0s)`；9600 波特率下命令回显较慢。
5. **TFTP 端口占用用 bind 探测**：对 UDP/69 做一次 `bind`，成功=空闲、
   `OSError`=已被占用；比查进程更可靠。
6. **PC 侧 IP 自动探测**：用 `UDP connect` 到目标地址取本端 IP，比硬编码稳。

### 真机 E2E 已发现并修复的缺陷

- **#13 串口 `execute()` 回显剥离偶发失效（~7% @9600）**：提示符尾随空格
  晚到，落进下一条命令回显前，形成 `' echo TAG'`；剥离逻辑原先只匹配
  完全相等的首行。修复为 `strip()` 比较后失败率 1/15 → 0/30。
  （单测/mock 无法发现此类时序竞态——这是真机 E2E 的核心价值。）

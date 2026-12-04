# AGENTS.md

Agent 工作说明：关键信息、硬约束、用户偏好与操作手册；**不记项目历史**。
架构基线见 [docs/architecture.md](docs/architecture.md)，测试体系见 [docs/testing.md](docs/testing.md)，文档清单见 [docs/README.md](docs/README.md)。

## Commands
./winvenv是我们的venv环境，以下命令都要在venv里进行执行。
```bash
# Install (editable + dev deps)
pip install -e ".[dev]"

# Run all tests (297 non-hardware + 22 hardware = 319 static test defs, asyncio_mode=auto; Windows winvenv 实测 297 passed + 22 skipped)
pytest

# Run a single test file
pytest tests/remote_board/test_ssh.py

# Run a single test
pytest tests/remote_board/test_ssh.py -k connect

# With coverage
pytest --cov=mcp_tools --cov-report=term-missing

# Lint (src 与 extensions 零告警；tests/ 尚有 16 条既有 unused-import/E402)
ruff check src extensions

# Start the server (streamable-http on 0.0.0.0:3456)
python -m mcp_tools.server

# Serial CLI
python -m mcp_tools.tools.remote_board.cli --list-ports
python -m mcp_tools.tools.remote_board.cli --port /dev/ttyUSB0 send "ls"

# Relay client (公网中转，见 docs/architecture.md 与 MCP-TOOLS.md「服务端与客户端配置」)
python -m mcp_tools.relay_client            # 独立运行（读 config，relay_enabled=true）
python -m mcp_tools.relay_client --config X.json
```

## 红线

- `config/mcp-server.config.json` 已入库，作**示例 demo**：只放占位符/示例值；真实密钥（`token`、`relay_token`、构建服务器密码等）绝不写入该文件——部署时在目标机器本地填写。

## 使用约定

- 单实例：一台电脑只运行一个服务（重复启动被端口检测拒绝，见 usage.md §1.3）。
- 多 Test PC：每台 Test PC 配唯一 `relay_name`（作为 `dc-cloudflare-server` 的 `deviceId`，缺省 `default`；`load_config` 兼容 `worker_ws_url` / `device_token` / `device_id` 别名），MCP 服务显示名为 `Ica-mcp-<deviceId>`；Remote PC 通过 `https://<worker>/d/<relay_name>/mcp` + OAuth 2.1 接入，桥接层自动将 OAuth `clientId` 映射为 `X-Client-ID` 透传给本地日志。见 MCP-TOOLS.md「服务端与客户端配置」。
- 连接状态全局共享（无客户端归属）：同一时刻只从一个入口操作串口/SSH 会话。

## 打包注意事项

- **编译安装包前必须确认 `config/mcp-server.config.json` 是 demo 版**（无真实 token / relay_name / relay_enabled=false）——否则真实值会打包进安装包。踩过：config 未 demo 化时把残留的 `relay_name` 打包进去，与安装向导插入的值形成 JSON 重复键，后值（打包值）覆盖用户输入，表现为"安装时填 A 装完却是 B"。
- 安装器（.iss `CurStepChanged`）对 `relay_name` 是**替换优先、无则插入**，安装后 config 只有一行、值 = 向导输入；`relay_enabled/relay_worker_url/relay_token` 无论勾选与否都会重写（勾选 → 写入向导值；**取消勾选 → 显式写回 `false`/空**，否则覆盖安装时旧 config 里的 `relay_enabled=true` 会残留）。
- 安装器不再硬编码中转密钥：`RelayWorkerUrl` / `RelayToken` 改为编译期 `#define`，用 `ISCC.exe /DRelayWorkerUrl=... /DRelayToken=...` 注入；**不注入时为空值**，不会打包出真实 token。
- **`runtime/python/` 不入库，但打包必需**：安装器 `.iss:41` 把 `..\runtime\python\*` 打成 `{app}\python`（面向无 Python 的客户机）。该目录是 CPython 3.11 embeddable 发行版的解压产物（约 180 MB / 7500 个文件），已进 `.gitignore`。**全新 clone 的机器上没有它，直接编译会失败**——从官方 `python-3.11.x-embed-amd64.zip` 解压到 `runtime\python\` 即可（保持 `python.exe` 位于该目录根下）。
- 换行策略由 `.gitattributes` 固化：文本文件一律 LF 入库/检出，`*.bat/*.cmd/*.ps1/*.iss/*.ini` 用 CRLF，二进制（`*.exe/*.dll/*.chm/*.docx` 等）标记 `binary` 以防被当文本改写。别再依赖各机器的 `core.autocrlf`。

## Architecture

架构基线（拓扑、启动序列、模块职责、CLI 客户端、配置与插件系统）见 [docs/architecture.md](docs/architecture.md) — 权威：架构与模块职责。

## Testing

测试怎么跑、分层与 mock/E2E 约定见 [docs/testing.md](docs/testing.md) — 权威：测试体系；当前静态口径 297 非硬件用例 + 22 hardware（Windows `winvenv` 实测 297 passed + 22 skipped；真机用例默认 skip）。

## 已知限制（当前状态，未修）

以下为已确认但**未修复**的既有局限，评估改动前先知悉：

- `remote_board/protocol.py` `save_connection`：直接调底层 `save_connection` 时旧连接仍走 `ensure_future` 断开（`ssh_connect` / `serial_connect` 工具层已改为同步 `await` 先断后写）。
- `gui.py`：`mcp_call` 探测超时 `3.0s` 偏短，TFTP/隧道状态在高负载时偶发“取不到”。
- `sc_board` `file_get`：全量默认上限仍为 64MB（超出桥接单条消息 20MB `MAX_ASSEMBLED_BYTES` 上限时应传 `offset` / `tail_bytes` / 较小 `max_bytes` 分片读取；单帧超 900KB 会自动分片传输）。

## Behavioral Guidelines

Guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

When install  python package,plese use tunsa miror.
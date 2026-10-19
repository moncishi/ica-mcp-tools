# AGENTS.md

Agent 工作说明：关键信息、硬约束、用户偏好与操作手册；**不记项目历史**。
架构基线见 [docs/architecture.md](docs/architecture.md)，测试体系见 [docs/testing.md](docs/testing.md)，文档清单见 [docs/README.md](docs/README.md)。

## Commands
./winvenv是我们的venv环境，以下命令都要在venv里进行执行。
```bash
# Install (editable + dev deps)
pip install -e ".[dev]"

# Run all tests (176 passed + 22 hardware skipped, asyncio_mode=auto)
pytest

# Run a single test file
pytest tests/remote_board/test_ssh.py

# Run a single test
pytest tests/remote_board/test_ssh.py -k connect

# With coverage
pytest --cov=mcp_tools --cov-report=term-missing

# Lint
ruff check .

# Start the server (streamable-http on 0.0.0.0:3456)
python -m mcp_tools.server

# Serial CLI
python -m mcp_tools.tools.remote_board.cli --list-ports
python -m mcp_tools.tools.remote_board.cli --port /dev/ttyUSB0 send "ls"
```

## Architecture

架构基线（拓扑、启动序列、模块职责、CLI 客户端、配置与插件系统）见 [docs/architecture.md](docs/architecture.md) — 权威：架构与模块职责。

## Testing

测试怎么跑、分层与 mock/E2E 约定见 [docs/testing.md](docs/testing.md) — 权威：测试体系；当前基线 176 passed + 22 hardware skipped（真机用例默认 skip）。

## 已知限制（当前状态，未修）

以下为已确认但**未修复**的既有局限，评估改动前先知悉：

- `remote_board/protocol.py` `save_connection`：`except (RuntimeError, Exception)` 冗余；旧连接用 `ensure_future` 断开，失败静默。
- `remote_board/serial.py`：`ExecuteResult.duration_ms` 恒为 `0.0`（未实测计时）。
- `gui.py`：状态线程读 Tk `StringVar`（严格非线程安全）；`mcp_call` 超时 `3.0s` 偏短，TFTP/隧道状态偶发“取不到”。
- `sc_board` `file_get`：默认上限 64MB → 约 85MB base64 单条 JSON，可能超 MCP 消息上限。
- `mcp_board.py` CLI：缺 `serial` 的 `expect-send` / `set-baud` / `status` 子命令（功能缺口，非 bug）。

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
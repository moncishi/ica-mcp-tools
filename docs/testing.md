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

- 167 tests across `tests/`, `tests/remote_board/`, `tests/e2e/`
- `pytest-asyncio` with `asyncio_mode = "auto"` — no `@pytest.mark.asyncio` decorator needed (but present in some tests)
- E2E tests (`tests/e2e/`) verify FastMCP 3.x contract: `ToolError` → `isError=True`, stateless multi-call, unknown tool → `NotFoundError`；另含 token 中间件（`test_auth.py`）、参数提示 middleware（`test_param_hint.py`）与 `sc_board` 插件（`test_sc_board.py`）
- Remote board tests mock the transport layer (paramiko, pyserial)；串口新引擎（buffer/expect/读线程）见 `test_serial_expect.py`
- GUI 纯函数测试（配置合并/SSE 解析/端口探测，无 Tk 窗口）见 `tests/test_gui.py`
- 新增测试放 `tests/`（单元）或 `tests/remote_board/`、`tests/e2e/`（分层见上）；硬件相关一律 mock 传输层，不接真实设备
- 提交前基线：`pytest` 全绿（167 passed）+ `ruff check src tests` 无本次改动引入的告警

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

- 83 tests across `tests/`, `tests/remote_board/`, `tests/e2e/`
- `pytest-asyncio` with `asyncio_mode = "auto"` — no `@pytest.mark.asyncio` decorator needed (but present in some tests)
- E2E tests (`tests/e2e/`) verify FastMCP 3.x contract: `ToolError` → `isError=True`, stateless multi-call, unknown tool → `NotFoundError`
- Remote board tests mock the transport layer (paramiko, pyserial)
- 新增测试放 `tests/`（单元）或 `tests/remote_board/`、`tests/e2e/`（分层见上）；硬件相关一律 mock 传输层，不接真实设备
- 提交前基线：`pytest` 全绿（83 passed）+ `ruff check src tests` 无本次改动引入的告警

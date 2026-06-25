# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install (editable + dev deps)
pip install -e ".[dev]"

# Run all tests (154 tests, asyncio_mode=auto)
pytest

# Run a single test file
pytest tests/knowledge_base/test_indexer.py

# Run a single test
pytest tests/knowledge_base/test_indexer.py::test_specific_name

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

This is a **FastMCP 3.x** server (`mcp-tool-collection`) providing two tool groups:

### Server startup sequence (`src/mcp_tools/server.py`)
1. Load config from `config/mcp-server.config.json` (or defaults)
2. Start background embedding-model load via `run_in_executor` (non-blocking)
3. Register built-in tool sets (`remote_board.register()`, `knowledge_base.register()`)
4. Discover user plugins from `extensions/` directory
5. Run with `stateless_http=True` transport

### Remote Board (`src/mcp_tools/tools/remote_board/`)
- **Protocol-specific tools**: 9 MCP tools split by protocol — SSH (`ssh_connect/disconnect/execute/upload/download`) and Serial (`serial_connect/disconnect/send/read`). No unified `board_*` tools.
- **SSH** (`ssh.py`): `SSHConnection` via paramiko + `asyncio.to_thread`. `ssh_execute` returns output + exit code. File transfer via SFTP.
- **Serial** (`serial.py`): `SerialConnection` via pyserial. `serial_send` writes data only, `serial_read` reads buffer only — AI orchestrates send/read flow. No file transfer.
- **Connection registry**: Module-level `_connections` dict in `protocol.py` — keyed by `"{protocol}://{host}:{port}"`. All connections auto-disconnected on server shutdown.
- **Thread safety**: Each connection uses an `asyncio.Lock`; paramiko ops offloaded to `asyncio.to_thread`.

### Knowledge Base (`src/mcp_tools/tools/knowledge_base/`)
- **VectorDB** (`vectordb.py`): Pure-numpy vector store using dot-product on L2-normalized embeddings (= cosine similarity). Replaced hnswlib for portability.
- **Embedding** (`embedding.py`): Singleton `sentence-transformers` model loaded in a thread executor. `is_ready()` gates all KB operations. `chunk_text()` splits on paragraph boundaries (`\n\n`) then sentence boundaries (`. `), falling back to character count.
- **State**: `KBState` dataclass holds `db`, `documents`, `source_map`, `base_dir` — module-level singleton shared across KB tool handlers.
- **File safety** (`files.py`): `_resolve_safe()` uses `Path.resolve().is_relative_to()` to prevent path traversal. Max read 10MB, max append 1MB.

### Configuration (`src/mcp_tools/config.py`)
Dataclass hierarchy: `AppConfig` → `EmbeddingConfig`. Loaded from JSON with defaults for all fields. Config file path resolved relative to CWD.

### Plugin system (`src/mcp_tools/plugin.py`)
Scans `extensions/` directory for subdirectories that export `register(mcp: FastMCP) -> None`. Failed plugins are skipped with `[SKIP]` log warning — other plugins and the server continue unaffected. Directory names must be valid Python identifiers.

## Testing

- 154 tests across `tests/`, `tests/remote_board/`, `tests/knowledge_base/`, `tests/e2e/`
- `pytest-asyncio` with `asyncio_mode = "auto"` — no `@pytest.mark.asyncio` decorator needed (but present in some tests)
- E2E tests (`tests/e2e/`) verify FastMCP 3.x contract: `ToolError` → `isError=True`, stateless multi-call, unknown tool → `NotFoundError`
- Remote board tests mock the transport layer (paramiko, pyserial)
- KB tests use real embedding model loading; some mock it

# CLAUDE.md

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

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
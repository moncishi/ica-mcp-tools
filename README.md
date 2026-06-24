# MCP Tool Collection

A Python rewrite of a TypeScript MCP tool collection providing:

- **Remote board control** — Serial (pyserial), SSH (paramiko), Telnet (telnetlib3)
- **Personal knowledge base** — Semantic search via hnswlib + sentence-transformers
- **Plugin system** — User-extensible via `extensions/` directory

Built on [FastMCP 3.x](https://github.com/jlowin/fastmcp) with Python 3.10+ asyncio.

## Install

```bash
pip install -e .
```

For development:

```bash
pip install -e ".[dev]"
```

## Configuration

Create `config/mcp-server.config.json` (optional — all fields have defaults):

```json
{
  "port": 3456,
  "knowledge_base_dir": "./kb",
  "plugin_scan_path": "./extensions/",
  "embedding": {
    "provider": "local",
    "model": "all-MiniLM-L6-v2",
    "cache_dir": "C:/huggingface/cache",
    "local_files_only": true
  }
}
```

## Claude Desktop / MCP Config

Add to your `mcp.json` (Claude Desktop config):

```json
{
  "mcpServers": {
    "mcp-tool-collection": {
      "command": "uv",
      "args": [
        "run",
        "--with",
        "fastmcp>=3.0.0",
        "--with",
        "pyserial",
        "--with",
        "paramiko",
        "--with",
        "telnetlib3",
        "--with",
        "hnswlib",
        "--with",
        "sentence-transformers",
        "--with",
        "python-docx",
        "mcp",
        "run",
        "/path/to/mcp-tool-collection/src/mcp_tools/server.py"
      ]
    }
  }
}
```

Or use the CLI script:

```bash
mcp-tools
```

## Start

```bash
python -m mcp_tools.server
```

The server listens on `0.0.0.0:3456` with `streamable-http` transport.

## Tools

### Remote Board

| Tool | Description |
|------|-------------|
| `board_connect` | Open a connection (ssh/serial/telnet) |
| `board_disconnect` | Close a connection |
| `board_execute` | Run a command on the board |
| `board_upload` | Upload a file to the board |
| `board_download` | Download a file from the board |

### Knowledge Base

| Tool | Description |
|------|-------------|
| `kb_search` | Semantic search over indexed documents |
| `kb_build_index` | Scan a directory and build/rebuild the vector index |
| `kb_list_files` | List files in the KB directory (tree, max 5 levels) |
| `kb_read_file` | Read a file from the KB |
| `kb_append_file` | Append content to a KB file |

## Extend: Plugin Protocol

You can add custom tools by creating a plugin in the `extensions/` directory.

**Constraint:** The plugin directory name must be a valid Python identifier
(letters, digits, underscores; not starting with a digit). Hyphens are not
allowed.

### Example

Create `extensions/my_tools/__init__.py`:

```python
from fastmcp import FastMCP

def register(mcp: FastMCP) -> None:
    @mcp.tool(name="hello")
    async def hello(name: str) -> str:
        """Say hello to someone."""
        return f"Hello, {name}!"
```

Restart the server. The plugin is auto-discovered and `hello` is registered.

### Failure Isolation

If a plugin fails to import, has no `register()` function, or `register()`
raises an exception, the server logs `[SKIP]` and continues. Other plugins
are not affected.

## Serial CLI

```bash
python -m mcp_tools.tools.remote_board.cli --list-ports
python -m mcp_tools.tools.remote_board.cli --port COM3 send "ls"
python -m mcp_tools.tools.remote_board.cli --port /dev/ttyUSB0 send_expect "echo ok" ".*\$" 10
```

## Tests

```bash
pytest
```

With coverage:

```bash
pytest --cov=mcp_tools --cov-report=term-missing
```

## Project Structure

```
mcp-tool-collection/
├── src/
│   └── mcp_tools/
│       ├── server.py          # FastMCP entry-point + lifespan
│       ├── config.py          # JSON config loader
│       ├── plugin.py          # Plugin protocol + auto-discovery
│       ├── shared/
│       │   └── logger.py      # Logging setup
│       └── tools/
│           ├── remote_board/  # Serial / SSH / Telnet tools
│           └── knowledge_base/ # Vector search + file tools
├── extensions/                # User plugins (auto-discovered)
├── config/                    # Server config
└── tests/                     # pytest suite
```

## License

MIT

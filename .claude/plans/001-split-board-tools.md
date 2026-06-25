# Plan: 拆分 board_* 工具为协议专属命令

## 目标

将 5 个统一的 `board_*` MCP 工具拆分为 SSH 和 Serial 各自独立的工具，移除 Telnet 支持。

## 最终工具清单

### SSH（5 个工具）
| 工具名 | 语义 |
|--------|------|
| `ssh_connect` | 建立 SSH 连接（host, port, username, password） |
| `ssh_disconnect` | 关闭 SSH 连接 |
| `ssh_execute` | 执行命令，等待 exit_code（真正的命令执行） |
| `ssh_upload` | SFTP 上传 |
| `ssh_download` | SFTP 下载 |

### Serial（4 个工具，无文件传输）
| 工具名 | 语义 |
|--------|------|
| `serial_connect` | 打开串口（port, baudrate, timeout） |
| `serial_disconnect` | 关闭串口 |
| `serial_send` | 纯写入串口（不等响应） |
| `serial_read` | 纯读取串口缓冲区（超时返回已有数据） |

## 变更清单

### 1. `protocol.py` — 更新 ABC 和连接注册
- `ConnectionConfig.protocol`: `Literal["ssh", "serial", "telnet"]` → `Literal["ssh", "serial"]`
- `ProtocolConnection` ABC: 移除 `upload`/`download` 抽象方法，`execute` 只保留在 SSH 子类中（不作为 ABC 要求）
  - 但为了不破坏 file_transfer 的 transport 接口，`execute` 保留在 ABC 中作为可选
  - 实际上更好的做法：**不改 ABC**，serial 的 `execute`/`upload`/`download` 保留但不再暴露为 MCP 工具。ABC 保持不变。
- 决定：**ABC 不变**，SerialConnection 保留所有方法（内部兼容），只是 MCP 工具层不暴露 upload/download/execute。

### 2. `__init__.py` — 完全重写工具注册
- 移除 5 个 `board_*` 工具
- 新增 9 个工具：`ssh_connect`, `ssh_disconnect`, `ssh_execute`, `ssh_upload`, `ssh_download`, `serial_connect`, `serial_disconnect`, `serial_send`, `serial_read`
- 移除 `_create_connection` 工厂函数中的 telnet 分支
- SSH 工具直接实例化 `SSHConnection`，Serial 工具直接实例化 `SerialConnection`
- 连接 ID 格式改为 `ssh://host:port` 和 `serial://port_path:baudrate`

#### `serial_send` 实现
```python
@mcp.tool(name="serial_send")
async def serial_send(connection_id: str, data: str) -> str:
    """Write data to the serial port. Does not wait for response."""
    conn = get_connection(connection_id)
    if conn is None:
        raise ToolError(f"No active connection: {connection_id}")
    try:
        await conn.send(data.encode("utf-8"))
    except Exception as exc:
        raise ToolError(f"Send failed: {exc}") from exc
    return f"Sent {len(data)} bytes"
```

#### `serial_read` 实现
```python
@mcp.tool(name="serial_read")
async def serial_read(connection_id: str, timeout_s: float = 5.0) -> str:
    """Read data from serial port buffer. Returns whatever is available within timeout."""
    conn = get_connection(connection_id)
    if conn is None:
        raise ToolError(f"No active connection: {connection_id}")
    try:
        data = await conn.recv(timeout_s)
    except Exception as exc:
        raise ToolError(f"Read failed: {exc}") from exc
    return data.decode("utf-8", errors="replace") or "(no data)"
```

### 3. `telnet.py` — 删除文件

### 4. `serial.py` — 保留不变
- `send()` 和 `recv()` 方法已经存在，无需修改
- `execute()`/`upload()`/`download()` 保留（不暴露为 MCP 工具但代码不删，file_transfer 测试依赖）

### 5. `ssh.py` — 保留不变
- 所有方法保持原样

### 6. `file_transfer.py` — 保留不变
- 仍然被 SerialConnection 内部引用（虽然 MCP 工具层不再暴露）
- 保留给可能的未来使用或 CLI 工具

### 7. `cli.py` — 更新串口 CLI
- 移除 `send_expect` action（不再有 execute 语义）
- 保留 `send` 和 `recv`

### 8. `mcp_board.py` — 重写 CLI
- 移除 `board_connect`/`board_execute`/`board_disconnect` 调用
- 改为 SSH 和 Serial 各自的子命令：
  - `mcp_board.py ssh connect --host ... --username ... --password ...`
  - `mcp_board.py ssh exec <cid> "cmd"`
  - `mcp_board.py ssh upload <cid> <local> <remote>`
  - `mcp_board.py ssh download <cid> <remote> <local>`
  - `mcp_board.py ssh disconnect <cid>`
  - `mcp_board.py serial connect --port ... --baudrate ...`
  - `mcp_board.py serial send <cid> "data"`
  - `mcp_board.py serial read <cid> [--timeout 5]`
  - `mcp_board.py serial disconnect <cid>`

### 9. 测试文件

| 文件 | 操作 |
|------|------|
| `tests/remote_board/test_register.py` | 重写：移除 telnet 测试，改为测试新工具名 |
| `tests/remote_board/test_serial.py` | 更新：移除 `execute`/`upload`/`download` 测试，改为 `send`/`recv` 测试 |
| `tests/remote_board/test_serial_advanced.py` | 保留 `send`/`recv` 测试，移除 `upload`/`download` 测试 |
| `tests/remote_board/test_ssh.py` | 保留不变 |
| `tests/remote_board/test_ssh_advanced.py` | 保留不变 |
| `tests/remote_board/test_telnet.py` | 删除 |
| `tests/remote_board/test_telnet_advanced.py` | 删除 |
| `tests/remote_board/test_file_transfer.py` | 保留不变（file_transfer 模块保留） |
| `tests/e2e/test_rb_register.py` | 重写：验证新工具名 |
| `tests/e2e/test_server_integration.py` | 更新：`board_connect`→`ssh_connect` 等 |

### 10. `CLAUDE.md` — 更新文档
- 更新工具列表

## 实施顺序

1. `protocol.py` — 更新 Literal 类型
2. `__init__.py` — 重写工具注册（核心变更）
3. 删除 `telnet.py`
4. 更新 `cli.py`
5. 重写 `mcp_board.py`
6. 更新所有测试文件
7. 删除 telnet 测试文件
8. 更新 `CLAUDE.md`
9. 运行 `pytest` 验证全部通过

## 验证标准

- `pytest` 全部通过
- `ruff check .` 无错误
- 新工具名在 e2e 测试中验证注册
- Telnet 相关代码完全移除（除 third-party docs/）

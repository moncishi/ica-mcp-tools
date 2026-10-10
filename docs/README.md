# ICA MCP Tools

基于 FastMCP 3.x 的 Python MCP 工具服务，面向嵌入式板卡操作。

主要能力：

- 通过 SSH 或串口连接远程板卡、执行命令和传输文件
- 从 `extensions/` 自动发现用户自定义 MCP 工具

## 技术栈

- Python 3.10+、asyncio、FastMCP 3.x
- Paramiko、PySerial、httpx
- pytest、pytest-asyncio

## 安装

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

文本分块器使用 `tiktoken` 计算 token 数；依赖未安装或编码词表在离线环境中不可用时，会使用内置的近似计数器降级运行。

## 配置

服务默认读取 `config/mcp-server.config.json`。配置文件不存在时使用代码内默认值。

```json
{
  "port": 3456,
  "plugin_scan_path": "./extensions/"
}
```

## 启动 MCP 服务

```bash
.venv/bin/python -m mcp_tools.server
```

也可以使用安装后生成的命令：

```bash
mcp-tools
```

服务默认监听 `0.0.0.0:3456`，使用无状态 `streamable-http`，MCP 地址为：

```text
http://localhost:3456/mcp
```

MCP 客户端配置示例：

```json
{
  "mcpServers": {
    "ica-mcp-tools": {
      "type": "url",
      "url": "http://localhost:3456/mcp"
    }
  }
}
```

## MCP 工具

### SSH

| 工具 | 功能 |
| --- | --- |
| `ssh_connect` | 建立 SSH 连接并返回 `connection_id` |
| `ssh_disconnect` | 关闭 SSH 连接 |
| `ssh_execute` | 在已连接设备上执行命令 |
| `ssh_upload` | 通过 SFTP 上传文件，不可用时回退到传统 SCP |
| `ssh_download` | 通过 SFTP 下载文件，不可用时回退到传统 SCP |
| `ssh_relay_upload` | Windows 从 Ubuntu 拉取文件后转发到开发板 |

当 MCP 服务运行在 Windows、源文件位于 Ubuntu 时，先连接 ARM，再调用：

```json
{
  "connection_id": "ssh://192.168.1.1:22",
  "source_host": "<ubuntu-ip>",
  "source_port": 22,
  "source_username": "<ubuntu-user>",
  "source_password": "<ubuntu-password>",
  "source_path": "/home/build/package.ipk",
  "remote_path": "/tmp/package.ipk"
}
```

Windows MCP 会通过传统 SCP 将文件拉到临时目录，再通过目标连接上传到 ARM，完成后自动删除临时文件。源密码仅用于本次调用，不写入配置或磁盘。

### 串口

| 工具 | 功能 |
| --- | --- |
| `serial_connect` | 打开串口并返回 `connection_id` |
| `serial_disconnect` | 关闭串口 |
| `serial_send` | 向串口写入 UTF-8 文本，不等待响应 |
| `serial_read` | 在指定超时时间内读取串口缓冲区 |

串口交互采用显式的 `serial_send` / `serial_read` 两阶段流程，便于 MCP 客户端控制等待时机。

## 板卡命令行包装器

包内的 `mcp_tools.mcp_board` 是一个**纯 HTTP 客户端**：它不实现任何板卡逻辑，只是把命令行参数转成 `tools/call` 请求发给 `server.py`（服务端）。它面向只能执行 bash 的子代理、脚本和 CI；如果你的调用方都是 MCP 客户端（Copilot、Claude 等），这一节可以忽略。

通过 MCP HTTP 接口调用 SSH 和串口工具：

```bash
export MCP_URL="http://localhost:3456/mcp"

python -m mcp_tools.mcp_board ssh connect --host 192.168.1.20 --username root --password password
python -m mcp_tools.mcp_board ssh exec 'ssh://192.168.1.20:22' 'uname -a'

python -m mcp_tools.mcp_board serial connect --port /dev/ttyUSB0 --baudrate 115200
python -m mcp_tools.mcp_board serial send 'serial:///dev/ttyUSB0:115200' $'help\n'
python -m mcp_tools.mcp_board serial read 'serial:///dev/ttyUSB0:115200' --timeout 5
```

## 插件

在 `extensions/` 下创建一个合法的 Python 包，并导出 `register(mcp)`：

```python
from fastmcp import FastMCP


def register(mcp: FastMCP) -> None:
    @mcp.tool(name="hello")
    async def hello(name: str) -> str:
        """Return a greeting."""
        return f"Hello, {name}!"
```

例如保存为 `extensions/my_tools/__init__.py`。目录名必须是合法的 Python 标识符，不能包含连字符。插件导入或注册失败时会记录 `[SKIP]`，不会阻止其他插件和服务启动。

## 测试

```bash
.venv/bin/python -m pytest
.venv/bin/python -m pytest --cov=mcp_tools --cov-report=term-missing
```

硬件相关测试通过 mock 隔离 SSH 和串口传输层。

## 项目结构

```text
.
├── config/                     # MCP 配置
├── extensions/                 # 用户插件扫描目录
├── src/mcp_tools/
│   ├── server.py               # FastMCP 入口与生命周期
│   ├── config.py               # JSON 配置加载
│   ├── plugin.py               # 插件发现协议
│   ├── mcp_board.py            # MCP HTTP 命令行包装器
│   ├── shared/                 # 公共工具
│   └── tools/remote_board/     # SSH、串口和文件传输
├── tests/                      # pytest 测试
├── docs/                       # 架构、测试与历史归档文档
└── AGENTS.md                   # Agent 工作说明（约束与操作手册）
```

## 文档清单

| 文档 | 作用 | 权威 |
| --- | --- | --- |
| `AGENTS.md`（仓库根） | Agent 工作说明：硬约束、用户偏好、操作命令 | 当前状态与硬约束 |
| [architecture.md](./architecture.md) | 架构基线：拓扑、模块职责、数据流 | 架构与模块职责 |
| [testing.md](./testing.md) | 测试体系：怎么跑、怎么写、mock/E2E 约定 | 测试体系与基线 |
| `usage.md`（仓库根） | 详细使用指南（快速开始、工具、配置、排障） | 分步骤操作细节 |
| [py-rewrite-plan.md](./py-rewrite-plan.md) | 历史归档：项目起源实施计划 | 无（只读历史） |
| [deep-interview-py-rewrite-20260525.md](./deep-interview-py-rewrite-20260525.md) | 历史归档：起源需求访谈纪要 | 无（只读历史） |

各文档的角色、入库属性与更新时机见 `.agents/sort-out.config.txt`。

## License

MIT

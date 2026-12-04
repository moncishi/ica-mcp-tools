# ICA MCP Tools

基于 FastMCP 4.x 的 Python MCP 工具服务，面向嵌入式板卡操作。

主要能力：

- 通过 SSH 或串口连接远程板卡、执行命令和传输文件
- 从 `extensions/` 自动发现用户自定义 MCP 工具
- 公网中转：Remote PC 与 Test PC 跨网访问（双方无公网 IPv4 时经 Cloudflare Worker 中转，见 [MCP-TOOLS.md 服务端与客户端配置](../MCP-TOOLS.md#服务端与客户端配置)）

## 技术栈

- Python 3.10+、asyncio、FastMCP 4.x
- Paramiko、PySerial、httpx
- pytest、pytest-asyncio

## 安装

直接安装安装包 `installer/Output/ica-mcp-server-setup-<version>.exe`，装完即可用，无需命令行操作。

## 开发运行

源码开发使用仓库自带的虚拟环境（Windows）：

```powershell
# 启动 MCP 服务
.\winvenv\Scripts\python -m mcp_tools.server

# 运行测试 / Lint
.\winvenv\Scripts\pytest
.\winvenv\Scripts\ruff check src extensions
```

## 配置

服务默认读取 `config/mcp-server.config.json`。配置文件不存在时使用代码内默认值。

```json
{
  "port": 3456,
  "plugin_scan_path": "./extensions/",
  "token": "",
  "project_dir": "",
  "staging_dir": "D:\\ica-mcp\\files",
  "readonly_allowed_dirs": [],
  "tftp_backend": "builtin",
  "tftpd32_dir": "D:\\ica-mcp\\tftpd32",
  "server_host": "",
  "server_user": "",
  "serial_rx_max_mb": 1,
  "serial_default_baud": 115200,
  "tunnel_forwards": [
    {"local_port": 19400, "target_host": "192.168.1.1", "target_port": 22},
    {"local_port": 19200, "target_host": "192.168.1.1", "target_port": 23}
  ],
  "reconnect_interval_s": 15,
  "poe_enabled": false,
  "poe_host": "",
  "poe_user": "root",
  "poe_password": "",
  "poe_ports": [],
  "relay_enabled": false,
  "relay_worker_url": "",
  "relay_token": "",
  "relay_local_url": "http://127.0.0.1:3456/mcp",
  "relay_local_token": ""
}
```

`token` 非空时每个 HTTP 请求都必须带 `X-MCP-Token` 头，否则 401。字段说明见 [usage.md](../usage.md) 的配置参考。

## 启动 MCP 服务

```bash
# 安装包安装后生成的命令（开发环境命令见上节）：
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

共暴露 30 个 MCP 工具（详细参数与返回值见 [MCP-TOOLS.md](../MCP-TOOLS.md)）：

### 环境自发现与宿主机只读

| 工具 | 功能 |
| --- | --- |
| `host_status` | 枚举串口（零 DTR/RTS 复位风险）、活跃会话、可用 IPv4 网卡、探测出站 `preferred_ip`、`project_dir`、`staging_dir` 与启用的 PoE 映射 |
| `host_list_directory` / `host_read_file` / `host_search_files` / `host_search_content` / `host_file_info` | 宿主机白名单内只读目录浏览、按行/尾部读文本、文件名检索、正则内容检索、元数据与哈希（默认根目录为 `project_dir`，未配置时回落 `staging_dir`，可在 `readonly_allowed_dirs` 扩展） |
| `host_list_processes` | 枚举宿主机只读进程快照（PID / 名称 / 命令行 / 内存 / 状态），支持按名称过滤 |

### SSH

| 工具 | 功能 |
| --- | --- |
| `ssh_connect` | 建立 SSH 连接（支持密码 / `private_key`）并返回 `connection_id` |
| `ssh_disconnect` | 关闭 SSH 连接并清理注册表 |
| `ssh_execute` | 单次隔离 `exec_command` 命令执行，精确返回 `exit_code` 与 `[stderr]` |
| `ssh_shell_open` / `ssh_shell_exec` / `ssh_shell_send` / `ssh_shell_close` | 持久化 `invoke_shell` 交互 PTY 会话（保持 `cd`/环境变量与交互上下文） |
| `ssh_upload` | 从 `staging_dir` 通过 SFTP 上传文件，运行期 SFTP 失效自动回退 SCP |
| `ssh_download` | 下载文件至 `staging_dir` 精确路径，运行期 SFTP 失效自动回退 SCP |
| `ssh_relay_upload` | 从构建机 / Ubuntu 经 MCP server 中转上传至目标板卡（源端支持配置默认值回退） |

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
| `serial_connect` | 打开串口并返回 `connection_id`（支持预置 `dtr`/`rts`、`capture_file` 与 `reconnect_grace_s`） |
| `serial_disconnect` | 关闭串口并结束后台线程 |
| `serial_status` | 枚举检查串口存在性与本服务占用状态（绝不开关硬件串口） |
| `serial_execute` | 提示符环境下执行命令（清残留、追加 `line_ending`、支持自定义 `prompt_pattern` 与 ANSI 剥离） |
| `serial_expect_send` | 等提示符 → 发命令 → 等响应；支持多分支 `expect_any`、`pre/post` 超时均返回尾部 ≤64KB `output` |
| `serial_send` | 向串口写入文本（支持 `\xNN` 转义与可选 `timeout_s`），不等待响应 |
| `serial_read` | 读取累计数据（支持 `idle_timeout_s` 静默合并与 `peek=true` 非破坏性窥视） |
| `serial_set_baud` | 就地改波特率，不必断开重连（`capture_file` 与交互日志时间线零断档） |

连接后读线程持续采集（同时写入 `capture_file`），监控线程每秒探测端口、拔线立即报错。既可用 `serial_expect_send` 一步到位，也可用显式的 `serial_send` / `serial_read` 两阶段流程自行控制时机；`connection_id` 可用端口名（`COM3`）或省略（单会话时）。

### 文件、TFTP 与电源控制（`extensions/sc_board` 插件）

| 工具 | 功能 |
| --- | --- |
| `file_pull` | 从构建服务器 scp 拉取产物到 `staging_dir`（TFTP 根），返回 sha256 |
| `tftp_control` | start / stop / status 控制 TFTP 服务（支持 `builtin` 纯 Python 与 `tftpd32` 双轨切换） |
| `poe_control` | 控制与查询 TP-LINK TL-SG2206LP 交换机 `1-4` 口 PoE 上下电/重启与 `1-6` 口速率状态（支持串口/IP 映射定位） |
| `tunnel_control` | start / stop / status 管理 SSH 反向隧道（DUT 端口映射到服务器 `127.0.0.1`，看门狗自动重连） |
| `file_get` | 读取 `staging_dir` 下文件（串口日志等）并 base64 回传 |

上述文件类路径参数（含 `ssh_upload` / `ssh_download`、`capture_file`、`tftp_control`、`file_pull`、`file_get`）均严格限制在 `staging_dir` 内，拒绝 `..` 穿越与外部绝对路径。

## 板卡命令行包装器

包内的 `mcp_tools.mcp_board` 是一个**纯 HTTP 客户端**：它不实现任何板卡逻辑，只是把命令行参数转成 `tools/call` 请求发给 `server.py`（服务端）。它面向只能执行 bash 的子代理、脚本和 CI；如果你的调用方都是 MCP 客户端（Copilot、Claude 等），这一节可以忽略。

通过 MCP HTTP 接口调用 SSH 和串口工具：

```bash
export MCP_URL="http://localhost:3456/mcp"

python -m mcp_tools.mcp_board ssh connect --host 192.168.1.20 --username root --password password
python -m mcp_tools.mcp_board ssh exec 'ssh://192.168.1.20:22' 'uname -a'

python -m mcp_tools.mcp_board serial connect --port /dev/ttyUSB0 --baudrate 115200
python -m mcp_tools.mcp_board serial send 'serial:///dev/ttyUSB0' $'help\n'
python -m mcp_tools.mcp_board serial read 'serial:///dev/ttyUSB0' --timeout 5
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

```powershell
.\winvenv\Scripts\pytest
.\winvenv\Scripts\pytest --cov=mcp_tools --cov-report=term-missing
```

硬件相关测试通过 mock 隔离 SSH 和串口传输层，完整测试体系见 [testing.md](./testing.md)。

## 项目结构

```text
.
├── config/                     # MCP 配置
├── extensions/                 # 插件目录（自带 sc_board：TFTP/PoE/隧道/文件交换）
├── src/mcp_tools/
│   ├── server.py               # FastMCP 入口与生命周期
│   ├── gui.py                  # Tkinter 控制台/设置/帮助桌面面板
│   ├── config.py               # JSON 配置加载与 staging_dir 边界校验
│   ├── plugin.py               # 插件发现协议
│   ├── mcp_board.py            # MCP HTTP 命令行包装器
│   ├── relay_client.py         # 公网中转客户端（WS 隧道 → 本地 FastMCP）
│   ├── shared/                 # 公共模块（logger、network、interaction_log）
│   └── tools/remote_board/     # SSH（含交互 Shell）、串口引擎、中转与协议注册表
├── tests/                      # pytest 测试
├── docs/                       # 架构、测试与历史归档文档
├── thirdparty/                 # 第三方组件：logo、tftpd32（公网桥接 Worker 见独立仓库 dc-cloudflare-server）
└── AGENTS.md                   # Agent 工作说明（约束与操作手册）
```

## 文档清单

| 文档 | 作用 | 权威 |
| --- | --- | --- |
| `AGENTS.md`（仓库根） | Agent 工作说明：硬约束、用户偏好、操作命令 | 当前状态与硬约束 |
| [busy-logic.md](./busy-logic.md) | 业务逻辑：实现范围、串口交互行为契约、客户痛点驱动的设计取舍 | 业务行为与设计取舍 |
| [architecture.md](./architecture.md) | 架构基线：拓扑、模块职责、数据流 | 架构与模块职责 |
| [testing.md](./testing.md) | 测试体系：怎么跑、怎么写、mock/E2E 约定 | 测试体系与基线 |
| [code-review-remediation.md](./code-review-remediation.md) | 当前代码审查修复契约：范围、分工、验收清单 | 本轮修复范围与验收条件 |
| `usage.md`（仓库根） | 详细使用指南（快速开始、工具、配置、排障） | 分步骤操作细节 |
| `MCP-TOOLS.md`（仓库根） | 全部 MCP 工具的参数级参考（连接 ID、staging_dir、刷机调用序列） | 工具参数与返回值细节 |
| [py-rewrite-plan.md](./py-rewrite-plan.md) | 历史归档：项目起源实施计划 | 无（只读历史） |
| [deep-interview-py-rewrite-20260525.md](./deep-interview-py-rewrite-20260525.md) | 历史归档：起源需求访谈纪要 | 无（只读历史） |
| [langchain-官方文档阅读.docx](./langchain-官方文档阅读.docx) | 外部参考：LangChain 官方文档阅读笔记（与本项目无关） | 无 |

各文档的角色、入库属性与更新时机见 `.agents/sort-out.config.txt`。

## License

MIT

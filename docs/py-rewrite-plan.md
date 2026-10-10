# Implementation Plan: Python MCP 工具合集重写

## Metadata
- Plan ID: py-rewrite-20260525
- Spec: [deep-interview-py-rewrite-20260525.md](./deep-interview-py-rewrite-20260525.md)
- Source Project: `/home/ubuntu-file/Ai-helper` (TypeScript/Node.js)
- Created: 2026-05-25
- Revision: 5 (fix build-backend, ensure_future→create_task, add Phase 0 verifications)
- Status: pending approval (consensus reached — Critic approved after v5 fixes)

## RALPLAN-DR Summary

### Principles
1. **Pythonic by default** — 不机械翻译 TS 代码，用 Python 生态惯用模式（asyncio、context manager、Protocol/ABC）
2. **串口可靠性优先** — 提示符匹配 + 缓冲区清空 + 超时兜底，不再用 marker hack
3. **可维护性即功能** — 用户是 Python 开发者，代码清晰度和可修改性优先于性能/完备性
4. **渐进复杂度** — 知识库只做用户明确要求的操作，不提前实现文件监听/自动重索引
5. **FastMCP 高层抽象** — 用 FastMCP 装饰器定义工具，不裸写 MCP SDK 协议层
6. **MCP 陷阱先行验证** — 3 个已知陷阱必须在 Phase 0 实物验证通过后才写工具代码

### Decision Drivers
1. **串口/Telnet 可靠性** — TS 版的 marker hack 在不同板子间兼容性差，这是重写的核心动机
2. **个人维护能力** — 用户主力语言 Python，需要能独立阅读、修改、扩展所有代码
3. **SSH/Serial/Telnet 功能不退化** — 远程板子的核心能力不能比 TS 版少
4. **MCP 陷阱经验** — Phase 0 实物验证 FastMCP，不假设框架自动处理

### Viable Options
| Option | Approach | Pros | Cons |
|--------|----------|------|------|
| **A: FastMCP + pyserial + paramiko + hnswlib** (选) | FastMCP 框架，pyserial 直驱串口，paramiko 做 SSH，hnswlib 做向量搜索 | 全部 Python 原生包；pyserial 控制粒度最细；hnswlib 零外部服务依赖 | paramiko 同步 API 需要 asyncio 适配；FastMCP 3 个陷阱需先行验证 |
| B: FastMCP + pyserial + asyncssh + hnswlib | 用 asyncssh 替代 paramiko | asyncssh 原生 async，消除线程边界；无 paramiko 线程安全问题 | asyncssh 生态不如 paramiko 成熟；SFTP 行为略有差异 |
| C: FastAPI + mcp SDK + pexpect + ChromaDB | FastAPI 做 HTTP，裸 mcp SDK 做协议 | pexpect 自带提示符匹配；ChromaDB 搜索功能丰富 | ChromaDB 需要外部服务进程；裸 mcp SDK 需手动管理陷阱 |
| D: raw mcp SDK + pexpect + hnswlib | 不用 FastMCP，裸写协议层 | 完全控制协议细节 | 与用户"用 FastMCP"矛盾；手动处理 3 个陷阱；代码量大 |
| E: 全同步方案 | 连接管理器全部同步，MCP handler 包在 asyncio.to_thread() | 零线程安全问题；调试简单 | 违背"Pythonic by default"原则 |

**选择 A**：paramiko 的线程边界通过共享 ThreadPoolExecutor + per-connection Lock 管理。plan B 作为备选。

### Embedding / Vector Store Sub-Decisions
| Option | Approach | Pros | Cons |
|--------|----------|------|------|
| **hnswlib + sentence-transformers** (选) | pip install hnswlib + pip install sentence-transformers | 与 TS 版功能等价；零外部服务 | 首次下载模型 ~80MB，冷启动慢 |
| fastembed + hnswlib | Qdrant fastembed 库 | 模型小（10-50MB），冷启动快 | 模型选择少；API 稳定性待观察 |
| ChromaDB | pip install chromadb | 元数据过滤；持久化索引 | 额外服务进程依赖 |

**选择 hnswlib + sentence-transformers**：功能等价，模型加载用 `run_in_executor()` 避免阻塞事件循环。

## ADR: Architecture Decision Record

**Decision:** FastMCP 3.x 框架 + pyserial 直驱串口（提示符匹配+超时兜底）+ paramiko SSH（共享 ThreadPoolExecutor + per-connection Lock）+ telnetlib3 Telnet + hnswlib 向量搜索 + sentence-transformers embedding（后台 executor 加载）。Error handling 遵循 FastMCP 3.x 自然模式：`raise ToolError("msg")` 产生 `isError=True`，plain return 产生 `isError=False`。

**Drivers:**
- 用户明确要求 FastMCP（非裸 mcp SDK），Python 3.10+/asyncio/pip
- 串口必须用提示符匹配+超时兜底替代 marker hack（核心痛点）
- 知识库缩减为用户明确要求的操作（见 deep-interview Round 6）
- MCP 3 个陷阱必须在 Phase 0 实物验证

**Alternatives considered:**
- asyncssh：原生 async SSH。备选方案
- pexpect：抽象层太厚，用户需要 send/recv/send_expect 细粒度控制
- ChromaDB：需要外部服务进程
- fastembed：模型更小但 API 不如 sentence-transformers 成熟
- 全同步方案（Antithesis）：更简单但没有利用 Python 异步优势

**Why chosen:** 全部 Python 原生包，pip install 即用，零外部服务依赖。

**Consequences:**
- FastMCP 3.x 错误模式：handler 用 `raise ToolError("msg")` 产生 `CallToolResult(isError=True)`；成功用 plain return（`str`/`dict`/`ToolResult`）。不能用 `CallToolResult` 对象——FastMCP 3.x `Tool.convert_result()` 不识别它（只识别 `ToolResult`），会被序列化为 JSON text 丢失 `isError`
- FastMCP `run(transport="streamable-http", stateless_http=True)` 委托给 `uvicorn.Server.serve()` — 使用 FastMCP `lifespan` 做清理，不自定义 signal handler
- paramiko 共享 ThreadPoolExecutor + per-connection asyncio.Lock 保证线程安全
- 连接管理器 ProtocolConnection ABC 统一 Serial/SSH/Telnet 三种协议

**Follow-ups:**
- 后续迭代：Chromadb 迁移路径、stdio 传输、插件热加载

## Phase 0 Findings (to be validated, filled after Phase 0 runs)

| Trap | Expected Status in FastMCP 3.x | Phase 0 Result |
|------|-------------------------------|----------------|
| Stateless transport | `stateless_http=True` (default `False`). Set explicitly. | TBD |
| Frozen headers | Not an issue — Starlette headers are mutable (Node.js-specific concern) | TBD |
| OAuth probe | `auth=None` → no OAuth routes registered → Starlette returns 404 | TBD |

## Requirements Summary

将 `/home/ubuntu-file/Ai-helper`（TypeScript/Node.js MCP 工具合集）用 Python 彻底重写。FastMCP 3.x + pyserial/paramiko/telnetlib3 实现远程板子，hnswlib + sentence-transformers 实现知识库。

四个核心模块：
1. **MCP Server 核心** — FastMCP 3.x 装饰器定义工具，asyncio 驱动，lifespan 管理生命周期
2. **插件化扩展机制** — Plugin Protocol: `register(mcp: FastMCP) -> None`，`importlib` 自动发现
3. **远程板子工具集** — ProtocolConnection ABC 统一抽象，提示符匹配+超时兜底
4. **个人知识库工具集** — hnswlib 索引 + 语义检索 + 文件操作（5 个工具）

## Acceptance Criteria

- [ ] **Phase 0 闸门**: FastMCP 原型 + Claude Code 实物验证 3 个陷阱通过
- [ ] FastMCP Server 启动，Claude Code 通过 mcp.json 连接成功
- [ ] **串口 CLI**: `python -m mcp_tools.tools.remote_board.cli --port COM3 send "ls"` / `recv` / `send_expect "cmd" "prompt" 30`
- [ ] `--list-ports` 枚举可用串口
- [ ] 串口 send_expect: 发送命令 → 等待提示符正则匹配 → 匹配后读空缓冲区 → 返回完整输出
- [ ] 串口超时兜底: 超时后返回 `SendExpectResult`（`matched=False, timed_out=True`）+ 部分数据
- [ ] SSH: `board_connect(protocol="ssh", ...)` → `board_execute("uname -a")` → 正确输出 → `board_disconnect()`
- [ ] SSH 文件传输（SFTP）：upload → download → 内容一致
- [ ] Telnet: 连接 + 命令执行 + 文件传输（分块 base64）
- [ ] 知识库 `kb_build_index(dir)` → `kb_search(query)` → 返回相关文档片段含分数
- [ ] 知识库 `kb_append_file`, `kb_list_files`, `kb_read_file` 正确
- [ ] 路径遍历防护: `kb_read_file("../../../etc/passwd")` → `isError: true`
- [ ] 插件自动发现: 新建 `extensions/my_plugin/__init__.py`（`register(mcp)` 函数）→ 重启 → 工具注册
- [ ] 单个插件失败隔离: `[SKIP]` 日志 → 其他插件正常 → server 正常
- [ ] `pytest` 通过，覆盖率 > 80%

## Implementation Steps

### Phase 0: FastMCP 先行验证闸门（阻塞性—必须先通过）

**Step 0.1: FastMCP 原型 + 3 陷阱验证**
- 文件: `prototype/hello_mcp.py`
- FastMCP server（`stateless_http=True` 在 `run()` 调用中设置，**不**在构造函数中——FastMCP 3.x 已移除构造函数的 `stateless_http` 参数）。注册 `ping` 工具，`return "pong"`
- Handler 返回 plain `str`（FastMCP 3.x 自然模式：plain return → `isError=False`）
- 配置 `~/.claude/mcp.json` 连接，Claude Code 中实际调用 `ping`:
  1. **Stateless transport**: 连续 5 次 `ping` → 全部成功无 session 错误
  2. **Frozen headers**: 请求正常处理（Starlette headers 可写，非 Node.js 问题）
  3. **OAuth 探测**: `GET /.well-known/oauth` → Starlette 自然 404（`auth=None` 无 OAuth 路由）
- 记录结果到本计划 Phase 0 Findings 表
- **如果任一失败**: 评估修复难度。如 FastMCP 无法处理 → 降级到裸 mcp SDK

**Step 0.2: 依赖可用性验证**
- `python -c "import telnetlib3; print(telnetlib3.__version__)"`
- `python -c "import pyserial; print(pyserial.VERSION)"`
- `python -c "import hnswlib; print(hnswlib.__version__)"`
- `python -c "import docx; print(docx.__version__)"` — DOCX 解析依赖
- `python -c "from fastmcp.exceptions import ToolError; print('ToolError OK')"` — errors 使用 ToolError
- **Phase 0 通过后**，`prototype/hello_mcp.py` 保留作为后续 E2E 测试基座

### Phase 1: 项目骨架 + MCP Server 核心

**Step 1.1: 初始化 Python 项目**
- 文件: `pyproject.toml`
- Python 3.10+, asyncio, pip
- FastMCP: `>=3.0.0`（具体版本 Phase 0 锁定）
- Runtime deps: `fastmcp>=3.0.0`, `pyserial`, `paramiko`, `telnetlib3`, `hnswlib`, `numpy`, `sentence-transformers`, `python-docx`
- Dev deps: `pytest`, `pytest-asyncio`, `pytest-cov`
- `pyproject.toml` 必须配置 `src/` 布局:
  ```toml
  [project]
  name = "mcp-tool-collection"
  version = "0.1.0"
  requires-python = ">=3.10"

  [build-system]
  requires = ["setuptools>=64", "wheel"]
  build-backend = "setuptools.build_meta:__legacy__"

  [tool.setuptools.package-dir]
  "" = "src"

  [tool.setuptools.packages.find]
  where = ["src"]

  [project.scripts]
  mcp-tools = "mcp_tools.server:main"
  mcp-serial-cli = "mcp_tools.tools.remote_board.cli:main"
  ```
- 目录结构:
  ```
  mcp-tool-collection-py/
  ├── prototype/
  │   └── hello_mcp.py          # Phase 0 产物（保留）
  ├── src/
  │   └── mcp_tools/
  │       ├── __init__.py
  │       ├── server.py          # FastMCP 入口 + lifespan
  │       ├── config.py          # JSON 配置（dataclass + Literal）
  │       ├── plugin.py          # Plugin Protocol + 发现逻辑
  │       ├── tools/
  │       │   ├── __init__.py
  │       │   ├── remote_board/  # 内置远程板子工具集
  │       │   └── knowledge_base/ # 内置知识库工具集
  │       └── shared/
  │           └── logger.py
  ├── extensions/                # 用户扩展点（独立命名，避免与 src/mcp_tools/tools 冲突）
  │   └── __init__.py            # 确保 extensions/ 可被 import（空文件）
  ├── tests/
  ├── config/
  │   └── mcp-server.config.json
  ├── pyproject.toml
  └── README.md
  ```

**Step 1.2: 配置管理**
- 文件: `src/mcp_tools/config.py`
- `@dataclass` + `__post_init__` 验证
- Schema:
  ```python
  from dataclasses import dataclass, field
  from typing import Literal

  @dataclass
  class EmbeddingConfig:
      provider: Literal["local", "openai", "deepseek"] = "local"
      model: str = "all-MiniLM-L6-v2"
      api_key: str | None = None

  @dataclass
  class AppConfig:
      port: int = 3456
      knowledge_base_dir: str = "./kb"
      plugin_scan_path: str = "./extensions/"
      embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
  ```
- 路径解析: `pip install` 时用 `importlib.resources.files(__package__).parent` 推算包路径；`python -m` 运行时用 `Path.cwd()`

**Step 1.3: FastMCP Server + Lifespan**
- 文件: `src/mcp_tools/server.py`
- `create_app(config) -> FastMCP` 工厂函数（方便测试）
- **lifespan** 管理生命周期:
  ```python
  from contextlib import asynccontextmanager

  @asynccontextmanager
  async def lifespan(app: FastMCP):
      # startup: 后台加载 embedding model, 注册内置工具, scan user plugins
      embedding_future = asyncio.create_task(load_embedding_model(config))
      register_builtin_tools(app)
      discover_user_plugins(app, config.plugin_scan_path)
      yield
      # shutdown: disconnect ALL, close hnswlib
      await disconnect_all_connections()
      await close_vector_store()
  ```
- 不自定义 signal handler — FastMCP 的 `run()` 委托给 `uvicorn.Server.serve()` 管理信号
- **Error handling contract (FastMCP 3.x 自然模式)**:
  - **错误**: handler `raise ToolError("message")` — FastMCP 3.x 在 `call_tool()` 的 except 块捕获并转换为 `CallToolResult(isError=True)`
  - **成功**: handler `return` plain value (`str`, `dict`, 等) — FastMCP 3.x 自动包装为 `CallToolResult(isError=False)`
  - 简易 helper: `def tool_error(msg: str) -> NoReturn: raise ToolError(msg)`
  - **不使用 `CallToolResult` 对象作为返回值**（FastMCP 3.x `Tool.convert_result()` 只识别 `ToolResult`，不识别 `CallToolResult`）
- 参考: FastMCP 3.x 源码 `fastmcp.tools.base.Tool.convert_result()` 和异常处理路径
- 启动序列: `app.run(transport="streamable-http", host="0.0.0.0", port=config.port, stateless_http=True, show_banner=False)`
- CLI 入口: `python -m mcp_tools.server`

**Step 1.4: 日志**
- 文件: `src/mcp_tools/shared/logger.py`
- `logging.getLogger(__name__)` + 统一格式: `[timestamp] [LEVEL] [module] message`

### Phase 2: 远程板子工具集

**Step 2.0: ProtocolConnection 抽象基类 + 共享类型**
- 文件: `src/mcp_tools/tools/remote_board/protocol.py`
- 统一异步接口 + 共享 dataclass:
  ```python
  from dataclasses import dataclass, field
  from abc import ABC, abstractmethod
  from typing import Literal

  @dataclass
  class ConnectionConfig:
      protocol: Literal["ssh", "serial", "telnet"]
      host: str = ""
      port: int = 22
      username: str = ""
      password: str = ""
      private_key: str = ""   # SSH 私钥路径（与 password 二选一）
      baudrate: int = 115200
      timeout: float = 30.0
      prompt_pattern: str = r".*[#$>]\s*$"
      extra: dict = field(default_factory=dict)

  @dataclass
  class ExecuteResult:
      output: str
      exit_code: int | None = None
      duration_ms: float = 0.0
      timed_out: bool = False

  @dataclass
  class TransferResult:
      bytes_transferred: int
      duration_ms: float

  @dataclass
  class SendExpectResult:
      data: str | None
      matched: bool
      timed_out: bool
      match_position: int | None = None

  class ProtocolConnection(ABC):
      @abstractmethod
      async def connect(self, config: ConnectionConfig) -> None: ...
      @abstractmethod
      async def execute(self, command: str, timeout: float) -> ExecuteResult: ...
      @abstractmethod
      async def disconnect(self) -> None: ...
      @abstractmethod
      async def upload(self, local: str, remote: str) -> TransferResult: ...
      @abstractmethod
      async def download(self, remote: str, local: str) -> TransferResult: ...
  ```
- `board_execute` 统一为单个工具（`timeout_s: float = 30.0`），不设独立的 `board_execute_with_timeout` — Python asyncio 原生支持超时，TS 版拆分是历史遗留

**Step 2.1: 串口封装**
- 文件: `src/mcp_tools/tools/remote_board/serial.py`
- `pyserial` 逐字节非阻塞读取
- 实现 `ProtocolConnection`:
  - `async send(data: bytes)`
  - `async recv(timeout: float) -> bytes`
  - `async send_expect(command: str, prompt_pattern: str, timeout: float) -> SendExpectResult`
- 超时兜底: 返回部分数据 + `timed_out=True`，不抛异常不丢数据

**Step 2.2: SSH 封装**
- 文件: `src/mcp_tools/tools/remote_board/ssh.py`
- `paramiko.SSHClient` + **共享** `ThreadPoolExecutor(max_workers=4)`（所有 SSH 连接共享，从 config 读取 `max_workers`）
- **Per-connection `asyncio.Lock()`**: 确保同一连接的 `execute/upload/download` 串行化（paramiko channel 非线程安全）
- 实现 `ProtocolConnection`，所有 paramiko 操作通过 `asyncio.to_thread()`
- SFTP 文件传输；`AutoAddPolicy`（可配置）
- `Transport.set_keepalive(30)` 心跳保持连接

**Step 2.3: Telnet 封装**
- 文件: `src/mcp_tools/tools/remote_board/telnet.py`
- `telnetlib3` 异步客户端
- 实现 `ProtocolConnection`，提示符匹配复用 `SendExpectResult`

**Step 2.3.5: 分块 Base64 文件传输**
- 文件: `src/mcp_tools/tools/remote_board/file_transfer.py`
- 从 TS `file-transfer.ts:61-90` 移植:
  1. 读文件 → base64 编码
  2. 按 `chunkSize=2000` 字符分块
  3. 逐块 `echo '{chunk}' >> /tmp/__rb_upload_N.b64`
  4. `base64 -d /tmp/__rb_upload_N.b64 > target_path`
  5. 删除临时文件
- 下载反向操作；串口和 Telnet 共享此模块

**Step 2.4: 串口 CLI 测试脚本**
- 文件: `src/mcp_tools/tools/remote_board/cli.py`
- `python -m mcp_tools.tools.remote_board.cli --port COM3 send "ls"`
- `--list-ports` 调用 `pyserial.tools.list_ports`
- `--hex` hex dump 输出
- 支持 `--baudrate` 等所有串口参数

**Step 2.5: MCP 工具定义**
- 文件: `src/mcp_tools/tools/remote_board/__init__.py`
- `register(mcp: FastMCP) -> None` 注册 5 个工具:
  - `board_connect(protocol, host, port, username="", password="")`
  - `board_disconnect(connection_id)`
  - `board_execute(connection_id, command, timeout_s=30.0)` — 统一工具，接受秒级超时
  - `board_upload(connection_id, local_path, remote_path)`
  - `board_download(connection_id, remote_path, local_path)`
- 单协议单配置单连接
- Handler `raise ToolError("message")` 产生 `isError=True`

### Phase 3: 知识库工具集

**Step 3.1: 向量存储**
- 文件: `src/mcp_tools/tools/knowledge_base/vectordb.py`
- `hnswlib` Python 绑定 + `numpy`
- 接口: `init(dim)`, `add(ids, vectors)`, `search(query, k)`, `save(path)`, `load(path)`
- 启动时 `load(path)` 恢复已有索引（避免每次重启重建）

**Step 3.1.5: Embedding 模型非阻塞加载**
- 文件: `src/mcp_tools/tools/knowledge_base/embedding.py`
- `sentence-transformers` 模型在 `loop.run_in_executor()` 中加载
- `asyncio.Event()` 标志 `model_ready`
- 未就绪时 KB 工具返回 `"索引构建中，请稍后重试..."`
- 字符计数分块: ~2000 字符/块（与 TS 版一致，字符计数近似）

**Step 3.2: 文档索引**
- 文件: `src/mcp_tools/tools/knowledge_base/indexer.py`
- `build_index(directory)` → 扫描 md/txt/docx → 分块 → embedding → hnswlib
- DOCX: `python-docx` 提取文本
- 不实现文件监听/自动重索引（用户明确同意）

**Step 3.3: 语义搜索 + 文件操作**
- 文件: `search.py`, `files.py`
- `search(query, top_k=5) -> list[SearchResult]`
- `list_files(dir?) -> str` — 目录树（深度限制 5 层，参考 TS `files.ts`）
- `read_file(path) -> str` — 读取（限制 10MB，参考 TS `files.ts`）
- `append_file(path, content) -> str` — 追加（限制 1MB/次）
- 路径遍历: `Path(path).resolve().is_relative_to(Path(kb_dir).resolve())` (Python 3.9+)

**Step 3.4: MCP 工具定义**
- 文件: `src/mcp_tools/tools/knowledge_base/__init__.py`
- `register(mcp: FastMCP) -> None` 注册 5 个工具:
  - `kb_search(query, top_k=5)`
  - `kb_build_index(directory=".")`
  - `kb_list_files(directory=".")`
  - `kb_read_file(path)`
  - `kb_append_file(path, content)`
- 不包含的 TS 版工具:
  - `kb_write_file`（覆盖写入）— 用户未要求
  - `kb_reindex` — 手动重调 `kb_build_index` 即可
  - chokidar 文件监听 — 用户同意去掉

### Phase 4: 插件发现 + 集成

**Step 4.0: Plugin Protocol 定义**
- 文件: `src/mcp_tools/plugin.py`
- **Plugin API contract**:
  ```python
  from typing import Protocol

  class PluginProtocol(Protocol):
      """每个 extensions/ 子包必须导出 register(mcp: FastMCP) -> None 函数"""
      def register(self, mcp: FastMCP) -> None: ...

  def is_plugin(module) -> bool:
      return hasattr(module, "register") and callable(module.register)
  ```
- 插件接收 FastMCP 实例，通过 `mcp.tool(fn, name="my_tool")` 注册工具（FastMCP 3.x `tool()` 方法接受 `name=` 关键字参数）

**Step 4.1: 插件自动发现**
- 文件: `src/mcp_tools/plugin.py`
- 启动时将 `extensions/` 路径加入 `sys.path`
- `importlib.import_module(f"extensions.{name}")` 动态导入
- **约束**: 插件目录名必须是有效 Python identifier（不能有连字符、不能数字开头）。文档化此限制。
- 失败隔离:
  - import 错误 → `[SKIP]` + warn
  - 无 `register()` → `[SKIP]` + warn
  - `register()` 抛异常 → `[SKIP]` + warn
  - 所有情况下 server 继续，其他插件不受影响

**Step 4.2: 主入口整合**
- 文件: `src/mcp_tools/server.py`
- 内置工具集也用 `register()` 模式
- 启动序列（lifespan）:
  1. `load_config()`
  2. 后台 `asyncio.create_task(load_embedding_model())`
  3. `tools.remote_board.register(app)` + `tools.knowledge_base.register(app)`
  4. `discover_user_plugins(app, config.plugin_scan_path)`
  5. `app.run(transport="streamable-http", stateless_http=True, show_banner=False)` — FastMCP 管理 uvicorn + 信号

### Phase 5: 测试 + 文档

**Step 5.1: 串口测试**
- 文件: `tests/remote_board/test_serial.py`
- Mock pyserial: 提示符匹配、超时兜底、`SendExpectResult` 字段

**Step 5.2: SSH/Telnet 测试**
- 文件: `tests/remote_board/test_ssh.py`, `test_telnet.py`
- SSH: per-connection Lock 串行化、SFTP upload/download、超时
- Telnet: 提示符匹配 + 超时
- 分块 base64: `test_file_transfer.py`

**Step 5.3: 知识库测试**
- 文件: `tests/knowledge_base/test_vectordb.py`, `test_indexer.py`, `test_search.py`, `test_files.py`
- Mock embedding、路径遍历防护、文件大小限制

**Step 5.4: 插件发现测试**
- 文件: `tests/test_plugin.py`
- 临时目录 mock 插件（含 `register(mcp)`）
- 验证: 合法插件注册成功、非法插件 skip、import 失败 skip

**Step 5.5: E2E + ToolError 合约测试**
- 文件: `tests/e2e/test_server.py`
- 启动 server → MCP client 连接 → `list_tools` → `call_tool("ping", {})` → 验证返回 `isError=False`
- 创建 `raises` 工具（`raise ToolError("test error")`）→ `call_tool("raises", {})` → 验证返回 `isError=True` + `"test error"` 在 content 中
- Stateless: 连续 5 次 `list_tools` → 全部成功

**Step 5.6: README**
- 安装（`pip install -e .`）、配置（mcp.json）、启动、扩展开发（Plugin Protocol 示例）
- 插件目录名限制说明（必须 Python identifier）

## Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| FastMCP 未正确 handle 3 个 MCP 陷阱 | Critical | Phase 0 先行实物验证。如失败降级裸 mcp SDK |
| `ToolError` 未正确转换为 `isError` | Critical | E2E 测试验证 `raise ToolError("msg")` → `isError=True`；Phase 0 实物验证 |
| paramiko channel 并发 exec | High（数据错乱） | per-connection `asyncio.Lock()` + 共享 ThreadPoolExecutor |
| FastMCP `add_tool` 不支持外部注册 | High | Phase 0 验证 `add_tool` API；如不支持，插件改为返回 ToolDef dict |
| 提示符匹配在不同板子上不一致 | Medium | 正则可配置；超时兜底不丢数据；CLI 脚本实物验证 |
| sentence-transformers 阻塞启动 | Medium | `run_in_executor()` 后台加载；`model_ready` Event |
| 插件目录名含连字符无法 import | Medium | 文档化约束；推荐下划线命名 |
| 分块 base64 上传大文件 | Low | chunkSize=2000；超时可配置 |
| telnetlib3 API 不稳定 | Low | 备选: pexpect 或裸 socket |
| hnswlib wheel 不可用 | Low | 备选: faiss-cpu 或纯 numpy cosine |

## Verification Steps

1. **Phase 0 闸门**: Claude Code 实物 → 3 陷阱验证
2. **CallToolResult 合约**: `pytest tests/e2e/test_server.py -v -k "isError"`
3. **FastMCP 功能**: `pytest tests/e2e/test_server.py -v`
4. **串口**: `pytest tests/remote_board/test_serial.py -v`
5. **SSH**: `pytest tests/remote_board/test_ssh.py -v`
6. **分块 base64**: `pytest tests/remote_board/test_file_transfer.py -v`
7. **知识库**: `pytest tests/knowledge_base/ -v`
8. **插件发现**: `pytest tests/test_plugin.py -v`
9. **覆盖率**: `pytest --cov=mcp_tools --cov-report=term-missing --cov-fail-under=80`
10. **串口 CLI 实物**: `python -m mcp_tools.tools.remote_board.cli --list-ports` → `send_expect "echo hello" "prompt" 10`

## Changelog
- v1: Planner initial draft
- v2: Applied Architect + Critic feedback (Plugin Protocol, Phase 0 gate, ProtocolConnection ABC, chunked base64, error contract, KB scope, cold start, sys.path)
- v4: Applied Critic re-review feedback (FastMCP 3.x natural patterns)
  - CRITICAL: Error contract changed — handlers use `raise ToolError("msg")` for errors, plain return for success. No `CallToolResult` returns.
  - CRITICAL: Plugin registration uses `mcp.tool(fn, name="...")` (not `add_tool(fn, name="...")`)
  - CRITICAL: `stateless_http=True` moved to `app.run()` call (not constructor)
  - CRITICAL: `pyproject.toml` configured with `[tool.setuptools.package-dir]` for `src/` layout
  - MAJOR: `ConnectionConfig` dataclass defined (was referenced but never specified)
  - MINOR: `asyncio.ensure_future()` → `asyncio.create_task()` (Python 3.10+ idiomatic)
  - MINOR: Verification step 10 CLI command fixed
  - MINOR: E2E test now verifies `ToolError` → `isError` path
  - MINOR: Risk table updated for `ToolError` handling
  - MINOR: Removed stale `convert_result` module references (doesn't exist in FastMCP 3.x)
- v5: Applied final Critic review fixes
  - CRITICAL: Fixed `build-backend` from invalid `"setuptools.backends._legacy:_Backend"` to `"setuptools.build_meta:__legacy__"`
  - CRITICAL: Added `"wheel"` to build-system requires
  - MAJOR: Fixed remaining `asyncio.ensure_future` in Step 4.2 → `asyncio.create_task`
  - MAJOR: Added `stateless_http=True` and `show_banner=False` to Step 4.2 run() call
  - MINOR: Added `python-docx` and `ToolError` verification to Phase 0 Step 0.2
  - MINOR: Added `private_key` field to `ConnectionConfig` dataclass (SSH key auth)
  - MINOR: Added `version = "0.1.0"` to `[project]`
  - CRITICAL: `isError` return contract fixed — handlers **must** return `CallToolResult` objects (never dict). FastMCP 3.x `convert_result()` only passes through `CallToolResult` instances.
  - CRITICAL: Graceful shutdown uses FastMCP `lifespan` parameter (not custom signal handlers). FastMCP delegates to `uvicorn.Server.serve()` which owns signals.
  - CRITICAL: Phase 0 Findings table added — documents expected 3x trap behavior in FastMCP 3.x (stateless_http flag, Starlette mutable headers, auth=None → 404)
  - HIGH: `ExecuteResult` dataclass defined (was referenced but never specified)
  - HIGH: `board_execute_with_timeout` removed — consolidated to single `board_execute(connection_id, command, timeout_s: float = 30.0)`
  - MEDIUM: User plugin directory renamed `tools/` → `extensions/` (avoids import collision with `src/mcp_tools/tools/`)
  - MEDIUM: Plugin directory name constraint documented (must be valid Python identifier)
  - MEDIUM: ThreadPoolExecutor ownership clarified: shared executor across all SSH connections (not per-connection)
  - MEDIUM: Added Step 0.2 dependency verification (telnetlib3, pyserial, hnswlib)
  - LOW: FastMCP minimum version updated `>=0.4.0` → `>=3.0.0`
  - LOW: Added `CallToolResult` verification to E2E tests (Step 5.5)

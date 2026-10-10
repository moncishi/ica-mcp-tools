# Deep Interview Spec: Python MCP 工具合集重写

## Metadata
- Interview ID: py-rewrite-20260525
- Rounds: 10 (Round 0 topology + 9 interview rounds)
- Final Ambiguity Score: 18.8%
- Type: brownfield (重写现有 TypeScript 项目)
- Generated: 2026-05-25
- Threshold: 0.2 (20%)
- Threshold Source: default
- Initial Context Summarized: no
- Status: PASSED
- Source project: `/home/ubuntu-file/Ai-helper`

## Clarity Breakdown
| Dimension | Score | Weight | Weighted |
|-----------|-------|--------|----------|
| Goal Clarity | 0.85 | 35% | 0.298 |
| Constraint Clarity | 0.85 | 25% | 0.213 |
| Success Criteria | 0.70 | 25% | 0.175 |
| Context Clarity | 0.85 | 15% | 0.128 |
| **Total Clarity** | | | **0.812** |
| **Ambiguity** | | | **18.8%** |

## Topology
| Component | Status | Description | Coverage / Deferral Note |
|-----------|--------|-------------|--------------------------|
| MCP Server 核心 | active | Streamable HTTP MCP 协议层，FastMCP 实现 | FastMCP 选型已定，3个 MCP 陷阱已确认 |
| 插件化扩展机制 | active | FastMCP 框架下的工具集组织与自动发现 | Python 3.10+/asyncio/pip |
| 远程板子工具集 | active | SSH/Serial/Telnet 连接管理、提示符匹配+超时兜底命令执行、文件传输 | 串口行为已精确描述（提示符匹配 → 读空缓冲区 → 返回） |
| 个人知识库工具集 | active | 语义搜索（构建索引+检索）+ 文件追加内容 | 范围精简为3个核心操作 |

## Goal

将 TypeScript/Node.js 实现的个人 MCP 工具合集（`/home/ubuntu-file/Ai-helper`）用 Python 彻底重写，核心目标：

1. **串口/Telnet 可靠性** — 用提示符匹配+超时兜底替代 marker hack，解决 Node.js 生态对串口/Telnet 支持差的问题
2. **个人可维护性** — 用户主力语言是 Python，重写后能自主扩展和修改

## Constraints

- **语言**: Python 3.10+
- **异步**: asyncio
- **包管理**: pip
- **MCP 框架**: FastMCP（high-level，非裸 mcp SDK）
- **MCP 陷阱注意**:
  - Stateless transport: 每个请求需创建新的 transport+server 对（FastMCP 应自动处理）
  - Frozen headers: `mcp-protocol-version` header 删除需 try/catch
  - OAuth 探测: Claude Code v2.1+ 探测 `/.well-known/oauth`，需返回 404
- **远程连接协议**: SSH、Serial、Telnet
- **串口行为**: 发命令 → 等提示符匹配 → 匹配后读空缓冲区所有内容 → 与已读内容合并返回 → 超时兜底
- **知识库**: 构建索引 + 语义检索 + 追加内容（3个操作，不做文件监听/自动重索引）
- **配置**: JSON 配置文件，标准 `.claude/mcp.json` 集成
- **跨平台**: Ubuntu + Windows（WSL）

## Non-Goals

- 文件监听（chokidar → 去掉，不实现自动重索引）
- 知识库写入/覆盖文件（只做追加）
- 多会话管理（同一协议单连接）
- 生产级安全（测试设备，明文配置可接受）
- 后端与前端的分离架构
- JavaScript/TypeScript 源码
- stdio 传输

## Acceptance Criteria

- [ ] FastMCP Server 启动，Claude Code 通过 mcp.json 连接成功
- [ ] **串口 CLI 测试脚本**: 提供独立的命令行工具，可单独调用 `send`、`recv`、`send_expect` 测试串口操作
- [ ] 串口命令执行: `send_expect("command", prompt_pattern, timeout)` → 提示符匹配 → 读完缓冲区 → 返回完整输出
- [ ] 串口超时兜底: 超时后返回已读取的部分数据，而不是报错丢失
- [ ] SSH 连接+命令执行（paramiko）
- [ ] Telnet 连接+命令执行
- [ ] 文件上传/下载（base64 编码用于串口/Telnet，SFTP 用于 SSH）
- [ ] 知识库构建索引 → 语义搜索 → 返回相关文档片段
- [ ] 知识库追加内容到文件
- [ ] 新增工具集: 在 tools/ 下新建文件夹 → 重启后自动发现并注册
- [ ] 用户能独立理解和修改所有 Python 源码

## Assumptions Exposed & Resolved
| Assumption | Challenge | Resolution |
|------------|-----------|------------|
| "1:1 翻译 TS 版" | Pythonic 重构？ | 彻底 Pythonic 重写，不绑死 TS 架构 |
| "验收标准照搬 TS spec" | 可以重新定义吗？ | 以 Python 版重新定义 |
| "TS 版已经能跑了为什么重写？" | Contrarian | 串口/Telnet marker hack 不可靠 + 用户不会 Node.js |
| "知识库需要全部功能" | 最简可用？ | 构建索引 + 语义检索 + 追加内容，3个操作 |
| "用裸 mcp SDK" | FastMCP 够不够？ | FastMCP，注意 stateless transport/frozen headers/OAuth 探测 3 个坑 |
| "串口可靠性 = 精确定位命令结束" | 怎么实现？ | 提示符正则匹配 → 读完缓冲区 → 超时兜底，不再用 marker hack |

## Technical Context

- **MCP 框架**: FastMCP（高层封装，装饰器定义工具，自带 HTTP 传输）
- **SSH**: paramiko
- **Serial**: pyserial
- **Telnet**: telnetlib3 或 exscript
- **向量搜索**: hnswlib（Python 原生包）或 ChromaDB（Python 原生支持）
- **Embedding**: sentence-transformers（`all-MiniLM-L6-v2`）
- **DOCX 解析**: python-docx（仅读取文本）
- **异步**: asyncio（Python 标准库）
- **测试**: pytest + pytest-asyncio

## Project Structure (建议)
```
mcp-tool-collection-py/
├── src/
│   ├── server.py           # FastMCP 入口, MCP Server 启动
│   ├── config.py           # JSON 配置读取
│   ├── tools/
│   │   ├── remote_board/   # 远程板子工具集
│   │   │   ├── __init__.py # ToolSet 导出
│   │   │   ├── serial.py  # pyserial 封装 (send/recv/send_expect)
│   │   │   ├── ssh.py     # paramiko 封装
│   │   │   ├── telnet.py  # telnetlib3 封装
│   │   │   └── cli.py     # 串口测试 CLI 脚本
│   │   └── knowledge_base/ # 知识库工具集
│   │       ├── __init__.py
│   │       ├── indexer.py # 索引构建
│   │       ├── search.py  # 语义检索
│   │       └── files.py   # 追加内容
│   └── shared/
│       └── logger.py      # 日志
├── tests/
├── config/
│   └── mcp-server.config.json
├── pyproject.toml
└── README.md
```

## Ontology (Key Entities)

| Entity | Type | Fields | Relationships |
|--------|------|--------|---------------|
| MCP Server | core domain | transport, port, tool_registry | hosts Tools, connects to Claude Code |
| FastMCP | external system | tools, transport | wraps MCP protocol |
| Tool | supporting | name, description, parameterSchema, handler | belongs to one Tool Set |
| Tool Set | core domain | name, tools | contains Tools, discovered by server |
| Remote Board | external system | protocol, host, port, credentials | connected by Remote Board Tools |
| Serial Connection | supporting | port, baudrate, prompt_pattern, timeout | pyserial |
| SSH Connection | supporting | host, port, username, key/password | paramiko |
| Telnet Connection | supporting | host, port, prompt_pattern, timeout | telnetlib3 |
| Knowledge Base | core domain | documents, embeddings, index | searched by Knowledge Base Tools |
| Embedding Model | supporting | provider, model_name | used by Knowledge Base for vectorization |

## Ontology Convergence
| Round | Entity Count | Notes |
|-------|-------------|-------|
| 1 | 5 | MCP Server, Plugin System, Remote Board, Knowledge Base, Python Ecosystem |
| 3 | 6 | +Python Runtime (version 3.10+, asyncio) |
| 5 | 6 | Stable |
| 7 | 7 | +Connection State |
| 9 | 10 | +FastMCP, Serial Connection, SSH Connection, Telnet Connection, Embedding Model; -Plugin System (absorbed by FastMCP), -Python Ecosystem, -Python Runtime, -Connection State |

## Interview Transcript
<details>
<summary>Full Q&A (10 rounds)</summary>

### Round 0 (Topology)
**Q:** 4 top-level components confirmed?
**A:** All 4 confirmed (MCP Server 核心 / 插件系统 / 远程板子工具 / 知识库工具)

### Round 1
**Q:** 1:1 port vs Pythonic redesign?
**A:** 彻底 Pythonic 重构
**Ambiguity:** 66.5%

### Round 2
**Q:** Acceptance criteria: keep TS spec or redefine?
**A:** 重新定义 - 以 Python 版为准
**Ambiguity:** 62.3%

### Round 3
**Q:** Python version, async, plugin mechanism?
**A:** Python 3.10+ / asyncio / pip
**Ambiguity:** 54.3%

### Round 4 (Contrarian)
**Q:** What makes rewrite worthwhile?
**A:** 具体痛点
**Ambiguity:** 54.8%

### Round 5
**Q:** Specific pain points?
**A:** 串口/Telnet marker匹配不可靠 + Node.js 不是主力语言
**Ambiguity:** 44.5%

### Round 6 (Simplifier)
**Q:** KB minimal scope?
**A:** 能构建索引、能语义检索、可以向文档里面追加内容
**Ambiguity:** 37.3%

### Round 7
**Q:** Serial reliability behavior?
**A:** 先匹配提示符，超时兜底。匹配后读空缓冲区一起返回
**Ambiguity:** 31.8%

### Round 8 (Ontologist)
**Q:** FastMCP vs raw mcp SDK?
**A:** FastMCP + 注意3个MCP认证坑 (stateless transport / frozen headers / OAuth探测)
**Ambiguity:** 25.5%

### Round 9
**Q:** How to verify serial reliability?
**A:** 提供CLI测试脚本，可单独调用serial的send/recv/send_expect，命令行里测
**Ambiguity:** 18.8% ✓

</details>

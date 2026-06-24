# RAG 知识库模块重构记录

> 日期: 2026-06-24 | 状态: 已完成

---

## 1. 变更概述

将 `src/mcp_tools/tools/knowledge_base/` 从自研实现（numpy + sentence-transformers）迁移到 LangChain 框架（ChromaDB + DashScope）。

### 替换的组件

| 旧模块 | 新模块 | 原因 |
|--------|--------|------|
| `vectordb.py` (numpy brute-force) | `vectorstore.py` (ChromaDB PersistentClient) | 多 collection、持久化、标准接口 |
| `indexer.py` + `search.py` (自研) | `__init__.py` (`_do_ingest` + `kb_query`) | 逻辑合并 |
| `files.py` (文件管理) | 删除 | 不属于 RAG 职责 |
| `embedding.py` (sentence-transformers) | `embedding.py` (DashScopeEmbeddings) | 用户已有 DashScope 账号 |
| 依赖: hnswlib + numpy | 依赖: chromadb + langchain | 标准化 |

### 新增文件

```
src/mcp_tools/tools/knowledge_base/document_loader.py   ← 多格式加载 (txt/docx/pdf/md)
src/mcp_tools/tools/knowledge_base/vectorstore.py       ← ChromaDB 封装
tests/knowledge_base/test_vectorstore.py                ← 16 个测试
tests/knowledge_base/test_document_loader.py            ← 10 个测试
tests/knowledge_base/test_integration.py                ← 7 个集成测试
tests/knowledge_base/test_startup_flow.py               ← 8 个启动流测试
```

### MCP Tools 变更

旧 5 个工具删除 → 新 5 个：

| 工具 | 功能 |
|------|------|
| `kb_ingest` | 导入文件/目录（支持增量，文件 MD5 哈希比对） |
| `kb_query` | 语义检索 |
| `kb_list_collections` | 列出所有知识库及文档数 |
| `kb_delete_collection` | 删除知识库 |
| `kb_add_files` | 追加文件到已有知识库 |

### 新增配置项 (`config/mcp-server.config.json`)

```json
{
  "vectorstore_dir": "W:/home/ubuntu-file/ica-mcp-server/chromadb_data",
  "auto_ingest_dirs": ["W:/home/ubuntu-file/ica-mcp-server/knowledge_base"],
  "embedding": {
    "provider": "dashscope",
    "model": "text-embedding-v4",
    "api_key": "sk-xxx"
  }
}
```

| 字段 | 说明 |
|------|------|
| `vectorstore_dir` | ChromaDB 数据存储路径（默认 `~/.local/share/rag-mcp`） |
| `auto_ingest_dirs` | 服务器启动时自动入库的目录列表 |
| `embedding.api_key` | DashScope API 密钥（为空时读环境变量） |

---

## 2. 启动流程

```
Step 0: set_persist_dir(vectorstore_dir)       ← 先设路径
Step 1: load_model(api_key, model)             ← 加载 embedding 模型
Step 2: _auto_ingest(auto_ingest_dirs)         ← 自动入库（阻塞，完成后才继续）
Step 3: rb_tools.register + kb_tools.register  ← 注册 MCP 工具
Step 4: _discover_plugins                       ← 插件发现
yield → 开始接受 MCP 连接
```

**关键设计**：embedding 加载和 auto-ingest 是**阻塞**的，完成后才注册工具和接受连接。这样避免了工具未就绪时收到请求。

---

## 3. 增量更新机制

`kb_ingest` 通过文件 MD5 哈希判断是否需要重新处理：

```
文件 → _file_hash(path) → MD5
         ↓
对比 ChromaDB 中已存储的 file_hash 元数据
         ↓
相同 → 跳过（不调 DashScope API）
不同 → 先 embed → 再删旧数据 → 再 upsert 新数据
```

**注意**：首次 ingest 的旧数据没有 `file_hash` 字段，会全量处理。第二次起才会增量。

**执行顺序很重要**：先 embed → 再删旧数据 → 再写入。如果 embed 失败，旧数据不会丢失。

---

## 4. 遇到的问题和修复

### 🔴 Bug 1: kb_tools.register(app) 丢失

- **原因**: 编辑 lifespan_factory 时误删
- **症状**: KB 工具不注册，Claude Code 连不上
- **修复**: 在 Step 3 加回 `kb_tools.register(app)`

### 🟡 Bug 2: embedding.py 改 os.environ 竞态

- **原因**: `os.environ["DASHSCOPE_API_KEY"] = key` 在 thread executor 里执行
- **修复**: 改为 `DashScopeEmbeddings(model=model, dashscope_api_key=key)` 直接传参

### 🟡 Bug 3: kb_query 空结果 IndexError

- **原因**: `results.get("ids", [[]])[0]` 在 ChromaDB 返回空时报错
- **修复**: 加 `if not raw_ids or not raw_ids[0]` 安全检查

### 🟡 Bug 4: ChromaDB 同步调用阻塞 asyncio

- **原因**: `store.query()`、`store.list_collections()` 是同步方法
- **症状**: Claude Code 调 `kb_list_collections` 卡住 2 分钟
- **修复**: 所有 ChromaDB 调用包装 `await asyncio.to_thread(...)`

### 🟡 Bug 5: _file_hash() 同步读文件阻塞

- **原因**: 大 PDF 的 MD5 计算在协程里同步执行
- **修复**: 改为 `await asyncio.to_thread(_file_hash, src)`

### 🟡 Bug 6: 先删旧数据再 embed，失败时数据丢失

- **原因**: 删除旧 chunks → embedding 失败 → 新数据没写入
- **修复**: 改为先 embed → 再删 → 再 upsert

### 🟡 Bug 7: set_persist_dir 调用顺序错误

- **原因**: `set_persist_dir` 在 lifespan 里调用太晚
- **症状**: ChromaDB 写到默认路径而非配置路径
- **修复**: 移到 lifespan 最前面（Step 0）

### 🟢 Bug 8: get_file_hashes batch_size 过大

- **原因**: ChromaDB `$in` 对大列表不稳定
- **修复**: batch_size 从 100 降到 10

---

## 5. 测试覆盖

总共 **150 个测试通过**（3 个预存失败与本次无关，是 app name 不匹配）。

| 测试文件 | 数量 | 覆盖内容 |
|----------|------|---------|
| `test_vectorstore.py` | 16 | ChromaDB CRUD、hash 查询、删除 |
| `test_document_loader.py` | 10 | 多格式加载、分块、过滤 |
| `test_integration.py` | 7 | MCP tool 调用模拟、增量跳过验证 |
| `test_startup_flow.py` | 8 | vectorstore_dir 生效、auto_ingest_dirs 生效 |
| `test_embedding_new.py` | 4 | embedding 状态管理 |
| `test_embedding.py` | 2 | embedding 基础 |
| `test_kb_tools.py` | 5 | MCP tool 错误处理 |
| 其他 (config/e2e/remote_board) | ~98 | 无回归 |

---

## 6. 关键教训

1. **asyncio 中不能直接调同步 I/O** — ChromaDB、文件读写都必须 `to_thread`
2. **先写后删** — 数据操作先完成新数据准备，再删除旧数据
3. **config 路径要在最早时机设置** — lifespan 初始化顺序很重要
4. **ChromaDB $in 操作有隐含限制** — batch_size=10 为宜
5. **集成测试要模拟真实调用链** — 用 FastMCP `call_tool()` 而不是直接调函数

---

## 7. 相关文件

- 使用说明: `usage.md`
- 配置文件: `config/mcp-server.config.json`
- 规格文档: `.omc/specs/deep-interview-rag-mcp-langchain.md`

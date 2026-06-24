# Deep Interview Spec: RAG 知识库模块重构 (LangChain + ChromaDB)

## Metadata
- Interview ID: rag-mcp-langchain-20260624
- Rounds: 4
- Final Ambiguity Score: 19.0%
- Type: brownfield
- Generated: 2026-06-24T07:18:00Z
- Threshold: 20%
- Threshold Source: default
- Initial Context Summarized: yes
- Status: PASSED

## Clarity Breakdown
| Dimension | Score | Weight | Weighted |
|-----------|-------|--------|----------|
| Goal Clarity | 0.85 | 35% | 0.298 |
| Constraint Clarity | 0.90 | 25% | 0.225 |
| Success Criteria | 0.70 | 25% | 0.175 |
| Context Clarity | 0.80 | 15% | 0.120 |
| **Total Clarity** | | | **0.810** |
| **Ambiguity** | | | **19.0%** |

## Topology

| Component | Status | Description | Coverage / Deferral Note |
|-----------|--------|-------------|--------------------------|
| Document Ingestion Pipeline | active | LangChain Loader 按文件类型分派(txt/docx/pdf/md)，RecursiveCharacterTextSplitter 分块 | 参考 `docs/langChain/000-rag/document_loader.py` 实现模式 |
| Embedding Layer | active | DashScope text-embedding-v2 为主，统一接口可扩展 OpenAI/本地 | Round 4 确认: DashScope 为主 |
| Vector Store (ChromaDB) | active | ChromaDB PersistentClient，多 collection，cosine 相似度 | 替换现有 numpy vectordb |
| MCP Tools | active | 新 tool 接口: ingest/query/list_collections/delete_collection/add_files | Round 2-3 确认: 删除所有旧 kb_* tools，直接替换 |
| Configuration | active | 第一版扩展现有 JSON 配置系统，可选 TOML | 设计文档方案降级为可选 |

## Goal

将现有 `src/mcp_tools/tools/knowledge_base/` 模块从自研实现（numpy vectordb + sentence-transformers + 自研分块）迁移到 LangChain 框架（ChromaDB + DashScope embeddings + LangChain DocumentLoader/TextSplitter），保持 FastMCP streamable-http 架构不变，删除所有旧 kb_* tools，提供新的 5 个 MCP tools（ingest/query/list_collections/delete_collection/add_files）。

## Constraints
- **架构**: 替换现有模块，保持 FastMCP server 不变（不建独立 MCP server）
- **框架**: LangChain 生态（langchain, langchain-community, langchain-text-splitters）
- **向量库**: ChromaDB PersistentClient，嵌入式，零配置
- **Embedding**: DashScope text-embedding-v2 为主（用户已有账号），接口可扩展
- **文件类型**: txt, doc/docx, pdf, md（第一版），html→md 转换，excel 后续补充
- **传输协议**: 保持现有 MCP over streamable-http（不改为 stdio）
- **目标硬件**: 8 核 CPU（Intel 265K），无 GPU 依赖
- **参考实现**: `docs/langChain/000-rag/document_loader.py` 的 MultiFormatDocumentLoader 模式

## Non-Goals
- 不建独立 MCP server（保持 in-process）
- 不支持 Excel 文件（后续补充）
- 不实现增量更新（MD5 hash 跳过）— 第一版每次全量入库
- 不实现 TOML 配置系统（第一版扩展现有 JSON）
- 不保留旧 kb_* tools（直接删除）
- 不保留文件管理工具（kb_list_files, kb_read_file, kb_append_file）

## Acceptance Criteria
- [ ] `ingest(path, collection, file_types)` tool 可将本地文件/目录导入 ChromaDB 知识库
- [ ] `query(question, collection, top_k)` tool 可在指定 collection 中语义检索
- [ ] `list_collections()` tool 列出所有已创建的 collection 及统计信息
- [ ] `delete_collection(collection)` tool 删除指定 collection
- [ ] `add_files(path, collection)` tool 向已有 collection 追加新文件
- [ ] 支持 txt, docx, pdf, md 文件格式加载
- [ ] ChromaDB PersistentClient 数据持久化到 `~/.local/share/rag-mcp/` 或配置路径
- [ ] 每个 collection 独立，查询不互相干扰
- [ ] DashScope embedding 正常工作（需要 DASHSCOPE_API_KEY 环境变量）
- [ ] 所有旧 kb_* tools 从 server 中移除
- [ ] 现有 remote_board tools 不受影响
- [ ] 服务器正常启动，embedding 模型异步加载不阻塞

## Assumptions Exposed & Resolved
| Assumption | Challenge | Resolution |
|------------|-----------|------------|
| 需要独立 MCP server | Round 1: 设计文档写 stdio 但现有是 streamable-http | 替换现有模块，保持 FastMCP |
| 旧工具需要保留兼容 | Round 2: 直接替换还是共存？ | 直接删除，干净替换 |
| 文件管理工具属于 KB | Round 3: kb_list_files 等在新设计中无对应 | 删除，不属于 RAG 职责 |
| OpenAI embedding 为主 | Round 4: 设计文档写 OpenAI 但参考实现用 DashScope | DashScope 为主（已有账号） |

## Technical Context

### 现有代码（将被替换）
- `src/mcp_tools/tools/knowledge_base/embedding.py` — sentence-transformers singleton, all-MiniLM-L6-v2
- `src/mcp_tools/tools/knowledge_base/vectordb.py` — numpy brute-force cosine similarity
- `src/mcp_tools/tools/knowledge_base/indexer.py` — 自研扫描/分块/入库
- `src/mcp_tools/tools/knowledge_base/search.py` — 自研语义搜索
- `src/mcp_tools/tools/knowledge_base/files.py` — 文件管理（将删除）
- `src/mcp_tools/tools/knowledge_base/__init__.py` — KBState + 5 个 kb_* tools

### 参考实现（可复用模式）
- `docs/langChain/000-rag/document_loader.py` — MultiFormatDocumentLoader 模式
  - PDF: PyMuPDFLoader (import fallback to PyPDFLoader)
  - DOCX: Docx2txtLoader
  - MD: 手动 read + Document
  - TXT: TextLoader
  - 分块: RecursiveCharacterTextSplitter(chunk_size=500, overlap=50)
- `docs/langChain/000-rag/config.py` — INI 配置管理模式

### 不变的部分
- `src/mcp_tools/server.py` — FastMCP server, lifespan, tool registration
- `src/mcp_tools/config.py` — JSON 配置系统（将扩展）
- `src/mcp_tools/tools/remote_board/` — 完全不受影响

## Ontology (Key Entities)

| Entity | Type | Fields | Relationships |
|--------|------|--------|---------------|
| Document | core domain | path, file_type, content, chunks | Document has many Chunks |
| Chunk | core domain | text, source, metadata, embedding | Chunk belongs to Document, Chunk stored in Collection |
| Collection | core domain | name, documents, embedding_model | Collection has many Documents, Collection backed by ChromaDB |
| EmbeddingBackend | supporting | provider, model, dimension | EmbeddingBackend generates embeddings for Chunks |
| MCPServer | external system | port, transport | MCPServer exposes Tools |

## Ontology Convergence

| Round | Entity Count | New | Changed | Stable | Stability Ratio |
|-------|-------------|-----|---------|--------|----------------|
| 1 | 5 | 5 | - | - | N/A |
| 2 | 5 | 0 | 0 | 5 | 100% |
| 3 | 5 | 0 | 0 | 5 | 100% |
| 4 | 5 | 0 | 0 | 5 | 100% |

Ontology fully converged by Round 2 — all 5 entities stable across 3 consecutive rounds.

## Interview Transcript

### Round 1
**Q:** 替换现有模块还是独立 MCP server？你的设计文档写的是独立 server (stdio)，但现有项目已经有 FastMCP server 和注册机制。
**A:** 替换现有模块，保持 FastMCP 架构
**Ambiguity:** 31.5% (Goal: 0.8, Constraints: 0.8, Criteria: 0.4, Context: 0.7)

### Round 2
**Q:** 现有 5 个 kb_* tools 怎么处理？
**A:** 直接替换，删旧工具
**Ambiguity:** 27.5% (Goal: 0.8, Constraints: 0.8, Criteria: 0.6, Context: 0.7)

### Round 3
**Q:** kb_list_files / kb_read_file / kb_append_file 这 3 个文件管理工具怎么处理？
**A:** 直接删除，不需要
**Ambiguity:** 22.8% (Goal: 0.85, Constraints: 0.8, Criteria: 0.7, Context: 0.7)

### Round 4
**Q:** 第一版 embedding 用哪个 provider？
**A:** DashScope 为主
**Ambiguity:** 19.0% (Goal: 0.85, Constraints: 0.9, Criteria: 0.7, Context: 0.8)

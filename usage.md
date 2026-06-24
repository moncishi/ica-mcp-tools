# ICA MCP Tools 使用指南

## 1. 快速开始

### 1.1 安装依赖

```bash
cd /home/ubuntu-file/ica-mcp-server
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]' -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 1.2 配置 API Key

编辑 `config/mcp-server.config.json`，填入你的 DashScope API Key：

```json
{
  "port": 3456,
  "knowledge_base_dir": "./kb",
  "plugin_scan_path": "./extensions/",
  "embedding": {
    "provider": "dashscope",
    "model": "text-embedding-v2",
    "api_key": "sk-你的dashscope密钥"
  }
}
```

或者使用环境变量（二选一）：

```bash
export DASHSCOPE_API_KEY=sk-你的dashscope密钥
```

> **优先级**：config 文件中的 `api_key` > 环境变量 `DASHSCOPE_API_KEY`

### 1.3 启动服务器

```bash
.venv/bin/python -m mcp_tools.server
```

服务器默认监听 `0.0.0.0:3456`，使用 streamable-http 传输。

### 1.4 在 Claude Code 中注册

在 `~/.claude/settings.json` 或项目的 `.claude/settings.json` 中添加：

```json
{
  "mcpServers": {
    "personal-tools": {
      "type": "url",
      "url": "http://192.168.1.10:3456/mcp"
    }
  }
}
```

---

## 2. 知识库工具（Knowledge Base）

知识库提供 5 个 MCP 工具，用于将本地文档向量化并语义检索。

### 2.1 工具列表

| 工具名 | 功能 | 必需参数 | 可选参数 |
|--------|------|----------|----------|
| `kb_ingest` | 将文件/目录导入知识库 | `path` | `collection`（默认自动）, `file_types` |
| `kb_query` | 语义检索 | `question` | `collection`（默认 "default"）, `top_k`（默认 5） |
| `kb_list_collections` | 列出所有知识库 | 无 | 无 |
| `kb_delete_collection` | 删除知识库 | `collection` | 无 |
| `kb_add_files` | 追加文件到已有知识库 | `path`, `collection` | `file_types` |

### 2.2 支持的文件格式

| 格式 | 扩展名 | 加载方式 |
|------|--------|----------|
| Markdown | `.md` | 直接读取全文 |
| 纯文本 | `.txt` | TextLoader (UTF-8) |
| PDF | `.pdf` | PyMuPDF 直接解析，**含表格提取** (page.find_tables()) |
| Word | `.docx` / `.doc` | Docx2txtLoader |

> **PDF 表格提取**：使用 PyMuPDF 内置的 `page.find_tables()` 规则引擎提取表格数据，
> 转为 Markdown 表格格式（`\| col1 \| col2 \|`），零模型依赖。
> 每个表格作为独立 chunk 存入知识库，metadata 标记 `source_type: "table"`。

### 2.3 混合检索机制

`kb_query` 使用 **混合检索**（语义向量 + BM25 关键词），通过 Reciprocal Rank Fusion (RRF) 合并：

```
用户查询
  ├─→ DashScope API 向量化 ──→ ChromaDB 语义检索（捕捉语义相关）
  └─→ BM25 关键词搜索       ──→ 精确匹配（代码/型号/编号）
                              ↓
                    RRF 合并两个结果集
                              ↓
                    返回 top_k 条结果
```

- **语义搜索**：适合"BSL 协议的 I2C 通信流程"这类自然语言问题
- **BM25 搜索**：适合"BSL_I2C_ADDR"、"0x61"这类精确关键词匹配
- **RRF 合并**：两个结果集按排名加权融合，确保重要结果不被遗漏

### 2.3 增量更新机制

`kb_ingest` 支持**文件级增量更新**，不会重复处理未变更的文件：

1. 每次 ingest 时，计算每个文件的 MD5 哈希值
2. 与 ChromaDB 中已存储的 `file_hash` 比对
3. **文件未变** → 跳过，不调 DashScope API（零开销）
4. **文件已变** → 删除旧 chunks，重新 embedding 并写入
5. **新文件** → 直接 embedding 并写入

这意味着你可以放心地重复运行 `kb_ingest` 而不用担心浪费 API 调用：

```
# 第一次：全部入库
kb_ingest(path="/home/gryphon/docs/mspm0-bsp")
# → "已入库 23 个文件，187 个文本块到 collection 'mspm0-bsp'"

# 修改了 2 个文件后再次运行
kb_ingest(path="/home/gryphon/docs/mspm0-bsp")
# → "已入库 2 个文件，15 个文本块（跳过 21 个未变更文件）到 collection 'mspm0-bsp'"
```

### 2.4 使用示例

#### 导入文档

```
# 导入整个目录（自动以目录名作为 collection）
kb_ingest(path="/home/gryphon/docs/mspm0-bsp")

# 指定 collection 名称
kb_ingest(path="/home/gryphon/docs/mspm0-bsp", collection="bsp-docs")

# 只处理特定文件类型
kb_ingest(path="/home/gryphon/docs", collection="my-kb", file_types=["md", "pdf"])
```

#### 语义检索

```
# 在默认 collection 中搜索
kb_query(question="BSL I2C 设备地址是多少？")

# 指定 collection 和返回数量
kb_query(question="UART 初始化流程", collection="bsp-docs", top_k=10)
```

#### 管理知识库

```
# 列出所有知识库
kb_list_collections()

# 删除知识库（不可恢复）
kb_delete_collection(collection="old-kb")

# 追加新文件到已有知识库
kb_add_files(path="/home/gryphon/docs/new-chapter.md", collection="bsp-docs")
```

---

## 3. 远程板子工具（Remote Board）

用于通过 SSH/Serial/Telnet 连接远程设备。

### 3.1 工具列表

| 工具名 | 功能 |
|--------|------|
| `board_connect` | 连接远程设备 |
| `board_execute` | 在设备上执行命令 |
| `board_disconnect` | 断开连接 |
| `board_upload` | 上传文件到设备 |
| `board_download` | 从设备下载文件 |

### 3.2 连接示例

```
# Telnet 连接 Buildroot 设备
board_connect(host="192.168.1.1", port=23, protocol="telnet", username="root", password="123456")

# 执行命令
board_execute(command="ls -la /tmp")

# 断开
board_disconnect(host="192.168.1.1", port=23, protocol="telnet")
```

---

## 4. 知识库工作机制详解

### 4.1 整体流程

```
本地文件 ──→ 文档加载 ──→ 文本分块 ──→ 向量化 ──→ 存入 ChromaDB
  (md/pdf/    (LangChain    (Recursive    (DashScope    (Persistent
   docx/txt)   Loader)      TextSplitter)  API)         Client)
```

### 4.2 文档加载（Document Loader）

根据文件扩展名自动选择加载器：

- **`.md`**：直接读取全文内容，保留 Markdown 格式
- **`.txt`**：使用 LangChain TextLoader，UTF-8 编码
- **`.pdf`**：使用 PyMuPDFLoader，按页提取文本（比 PyPDF2 快 5-10 倍）
- **`.docx`**：使用 Docx2txtLoader，提取纯文本

每个文档加载后会注入元数据：
```python
{
    "source": "/absolute/path/to/file.md",
    "file_type": ".md",
    "filename": "file.md",
    "page": None  # PDF 会有页码
}
```

### 4.3 文本分块（Text Splitting）

使用 `RecursiveCharacterTextSplitter` 将长文档切分为小块：

- **chunk_size = 500**：每个块最多 500 字符
- **chunk_overlap = 50**：相邻块重叠 50 字符（避免语义断裂）
- **分隔符优先级**：`\n\n`（段落）→ `\n`（换行）→ `。`（句号）→ ` `（空格）→ `""`（字符）

为什么需要分块？
- Embedding 模型有输入长度限制（通常 512 tokens）
- 小块检索精度更高，大块包含更多上下文
- 500 字符是中文文档的平衡点

### 4.4 向量化（Embedding）

调用 DashScope API 将文本转为向量：

- **模型**：`text-embedding-v2`（阿里云 DashScope 提供）
- **维度**：1536 维浮点向量
- **处理方式**：批量调用，通过 `run_in_executor` 异步执行不阻塞主线程
- **API Key 来源**：config 文件 > 环境变量

向量示例：
```
文本: "BSL I2C 设备地址为 0x61"
向量: [0.0234, -0.0891, 0.1456, ..., 0.0321]  # 1536 个浮点数
```

### 4.5 存储（ChromaDB）

使用 ChromaDB PersistentClient 持久化存储：

- **存储路径**：`~/.local/share/rag-mcp/`（可配置）
- **多 Collection**：每个知识库独立一个 collection，互不干扰
- **距离度量**：cosine 相似度（对文本语义最优）
- **持久化**：数据写入磁盘，重启不丢失

ChromaDB 目录结构：
```
~/.local/share/rag-mcp/
├── chroma.sqlite3          ← 元数据
├── <collection-id-1>/      ← 知识库 A 的向量数据
└── <collection-id-2>/      ← 知识库 B 的向量数据
```

### 4.6 语义检索（Query）

```
用户问题: "BSL I2C 设备地址是多少？"
    │
    ▼
[1] 问题向量化 ──→ DashScope API ──→ [0.0321, -0.0654, ...] (1536维)
    │
    ▼
[2] ChromaDB 查询 ──→ cosine 相似度比对 ──→ 找到 top_k 个最近邻
    │
    ▼
[3] 返回结果 ──→ {content, source, similarity_score, metadata}
```

返回结果示例：
```
Top 3 results for: BSL I2C 设备地址是多少？

1. [similarity: 0.92] bsl-protocol.md
   I2C BSL 设备地址为 0x61，通信流程...

2. [similarity: 0.87] bsl-protocol.md
   Connection → GetID → loadPassword...

3. [similarity: 0.83] mcu_upgrade.c
   #define BSL_I2C_ADDR 0x61
```

---

## 5. 配置参考

### 5.1 完整配置文件

`config/mcp-server.config.json`：

```json
{
  "port": 3456,
  "knowledge_base_dir": "./kb",
  "plugin_scan_path": "./extensions/",
  "embedding": {
    "provider": "dashscope",
    "model": "text-embedding-v2",
    "api_key": "sk-xxx",
    "cache_dir": null,
    "local_files_only": false
  }
}
```

### 5.2 配置项说明

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `port` | int | 3456 | 服务器监听端口 |
| `knowledge_base_dir` | string | "./kb" | 知识库文件目录 |
| `plugin_scan_path` | string | "./extensions/" | 插件扫描目录 |
| `embedding.provider` | string | "dashscope" | embedding 提供者 |
| `embedding.model` | string | "text-embedding-v2" | embedding 模型名 |
| `embedding.api_key` | string | null | API 密钥（为空时读环境变量） |
| `embedding.cache_dir` | string | null | 模型缓存目录 |
| `embedding.local_files_only` | bool | false | 是否只用本地缓存 |
| `vectorstore_dir` | string | "~/.local/share/rag-mcp" | ChromaDB 向量库存储路径 |
| `auto_ingest_dirs` | list[string] | [] | 启动时自动入库的目录列表 |

### 5.3 启动时自动入库

在 `auto_ingest_dirs` 中配置目录路径，服务器启动后会自动扫描并入库：

```json
{
  "auto_ingest_dirs": [
    "/home/gryphon/docs/mspm0-bsp",
    "/home/gryphon/docs/protocols"
  ]
}
```

- 每个目录自动以**目录名**作为 collection 名称
- 嵌入模型加载完成后才开始入库（不阻塞服务器启动）
- 未变更的文件会自动跳过（基于 MD5 哈希比对）
- 入库结果会输出到服务器日志中

### 5.3 环境变量

| 变量 | 说明 |
|------|------|
| `DASHSCOPE_API_KEY` | DashScope API 密钥（config 未设置时使用） |

---

## 6. 测试

```bash
# 运行所有测试
.venv/bin/pytest

# 只运行知识库测试
.venv/bin/pytest tests/knowledge_base/ -v

# 运行并查看覆盖率
.venv/bin/pytest --cov=mcp_tools --cov-report=term-missing
```

---

## 7. 故障排除

### 7.1 Embedding 模型加载失败

```
WARNING: Embedding model load failed — KB tools will return errors.
```

**原因**：DASHSCOPE_API_KEY 未设置或无效

**解决**：检查 `config/mcp-server.config.json` 中的 `api_key` 或设置环境变量

### 7.2 查询返回空结果

```
No results found in collection 'xxx'
```

**原因**：collection 为空或不存在

**解决**：先用 `kb_ingest` 导入文档，再用 `kb_query` 查询

### 7.3 ChromaDB 数据损坏

**解决**：删除 `~/.local/share/rag-mcp/` 目录，重新 `kb_ingest`

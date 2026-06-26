# Deep Interview Spec: ica-mcp-tool Web 知识库管理

## Metadata
- Interview ID: di-20260626-kb-web
- Rounds: 6
- Final Ambiguity Score: 19%
- Type: brownfield
- Generated: 2026-06-26
- Threshold: 20%
- Threshold Source: default
- Status: PASSED

## Clarity Breakdown
| Dimension | Score | Weight | Weighted |
|-----------|-------|--------|----------|
| Goal Clarity | 0.90 | 35% | 0.315 |
| Constraint Clarity | 0.85 | 25% | 0.213 |
| Success Criteria | 0.70 | 25% | 0.175 |
| Context Clarity | 0.70 | 15% | 0.105 |
| **Total Clarity** | | | **0.808** |
| **Ambiguity** | | | **19%** |

## Topology
| Component | Status | Description |
|-----------|--------|-------------|
| Flask 后端 API | active | Flask 框架，端口 8080，REST API，通过 HTTP 调用 FastMCP(3456) 的知识库工具 |
| Vue 前端 UI | active | Vue 3 + Vite + Element Plus，单页应用，Flask serve 打包后的静态文件 |
| 知识库管理功能 | active | 树形浏览(collection→文档→片段)、上传文件入库、输入文本片段入库、删除、编辑 |

## Goal
为现有 ica-mcp-tool FastMCP 服务器添加一个 Web 管理界面。第一个功能模块是知识库管理，支持通过网页查看已有知识库的文档和片段、上传新文件入库、输入文本片段入库、以及删除和编辑操作。

## Architecture
```
┌─────────────────────────────────────┐
│  用户浏览器                           │
│  http://host:8080                   │
└──────────────┬──────────────────────┘
               │
┌──────────────▼──────────────────────┐
│  Flask 后端 (port 8080)              │
│  - serve Vue dist/ 静态文件          │
│  - REST API: /api/kb/*              │
│  - HTTP 调用 FastMCP 工具            │
└──────────────┬──────────────────────┘
               │ HTTP
┌──────────────▼──────────────────────┐
│  FastMCP 服务器 (port 3456)          │
│  - kb_ingest / kb_query / kb_...    │
│  - ChromaDB + DashScope embeddings  │
└─────────────────────────────────────┘
```

## Constraints
- Flask 和 FastMCP 是两个独立进程，通过 HTTP 通信
- Flask 在 8080 端口，FastMCP 在 3456 端口
- 前端使用 Vue 3 + Vite + Element Plus
- Flask serve Vue 打包后的 dist/ 静态文件，用户只需访问 8080
- 前端和后端代码在同一项目中但目录分离（如 `web/` 和 `src/`）
- 复用现有知识库模块的逻辑，不重新实现

## Non-Goals
- 不做用户认证/权限控制（第一版）
- 不做知识库的创建/重命名（由 MCP 工具或 CLI 管理）
- 不做远程板管理的 Web 界面（仅知识库）
- 不做搜索功能（第一版，后续迭代）

## Acceptance Criteria
- [ ] Flask 后端在 8080 端口启动，提供 REST API
- [ ] Vue 前端打包后由 Flask serve，访问 http://host:8080 可打开管理界面
- [ ] 左侧树形导航：collection 列表 → 文档列表(含片段数量) → 点击展开片段内容
- [ ] 文件上传 Tab：选择文件(md/txt/pdf/docx)，选择 collection，上传后自动切片入库
- [ ] 文本片段 Tab：输入标题+内容，选择 collection，提交后入库
- [ ] 删除文档：从 collection 中删除指定文档及其所有片段
- [ ] 编辑片段：修改已有片段的内容
- [ ] 所有操作有加载状态提示（loading spinner）
- [ ] 所有操作有错误处理（错误消息展示）
- [ ] 开发时 Vite dev server 代理 API 到 Flask

## API Design (Flask REST)
```
GET    /api/kb/collections              → 列出所有 collection
GET    /api/kb/collections/<name>       → collection 详情(文档列表+片段数)
GET    /api/kb/collections/<name>/docs  → 文档列表
GET    /api/kb/documents?source=<path>  → 查看文档的片段
POST   /api/kb/ingest/file              → 上传文件入库
POST   /api/kb/ingest/snippet           → 提交文本片段入库
DELETE /api/kb/documents?source=<path>  → 删除文档
PUT    /api/kb/chunks/<id>              → 编辑片段内容
```

## Interview Transcript
<details>
<summary>Full Q&A (6 rounds)</summary>

### Round 0 — Topology
**Q:** 3个组件：Flask后端API(8080端口)、Vue前端UI、知识库管理功能。需要调整吗？
**A:** Looks right.

### Round 1 — Integration
**Q:** Flask 后端怎么跟现有的知识库模块交互？
**A:** HTTP 调 MCP — Flask 通过 HTTP 调用 FastMCP 的工具，完全解耦。

### Round 2 — View Pattern
**Q:** "查看原文档/片段"在网页上是什么样的交互？
**A:** 树形浏览 — 左侧列表选 collection → 显示文档名+片段数 → 点击展开看片段内容。

### Round 3 — Tech Stack
**Q:** 前端技术栈怎么选？
**A:** Vue 3 + Vite + Element Plus。Flask serve 打包后的静态文件。

### Round 4 — Add Content
**Q:** "增加文档"和"增加段落"怎么操作？
**A:** 分 Tab — 文件上传 Tab + 文本片段 Tab。

### Round 5 — Deployment
**Q:** Flask 和 Vue 怎么部署？
**A:** Flask serve 静态文件。单端口 8080。

### Round 6 — Scope
**Q:** 第一个版本做到什么程度算成功？
**A:** 完整功能 — 上传/查看/删除文档、输入/编辑/删除片段、加载状态、错误处理。
</details>

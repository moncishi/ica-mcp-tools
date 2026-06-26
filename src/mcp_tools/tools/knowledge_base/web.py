"""Knowledge Base web UI — file upload + text snippet ingestion.

Registers custom HTTP routes on the FastMCP server:
  GET  /kb          — Web UI page
  POST /kb/ingest   — Upload file or submit text snippet
  GET  /kb/api/collections — List collections (JSON)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path

from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

logger = logging.getLogger(__name__)


def register_web(mcp: FastMCP) -> None:
    """Register KB web routes on the FastMCP instance."""

    @mcp.custom_route("/kb", methods=["GET"])
    async def kb_ui(request: Request):
        return HTMLResponse(_HTML_PAGE)

    @mcp.custom_route("/kb/api/collections", methods=["GET"])
    async def kb_list_collections(request: Request):
        from mcp_tools.tools.knowledge_base import _get_store
        try:
            store = _get_store()
            collections = await asyncio.to_thread(store.list_collections)
            data = [{"name": c.name, "count": c.count} for c in collections]
            return JSONResponse({"collections": data})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

    @mcp.custom_route("/kb/ingest", methods=["POST"])
    async def kb_ingest_web(request: Request):
        from mcp_tools.tools.knowledge_base import _do_ingest
        from mcp_tools.tools.knowledge_base.embedding import is_ready

        if not is_ready():
            return JSONResponse(
                {"ok": False, "error": "Embedding model not ready"},
                status_code=503,
            )

        content_type = request.headers.get("content-type", "")

        try:
            if "multipart/form-data" in content_type:
                return await _handle_file_upload(request)
            elif "application/json" in content_type:
                return await _handle_text_snippet(request)
            else:
                return JSONResponse(
                    {"ok": False, "error": f"Unsupported content-type: {content_type}"},
                    status_code=400,
                )
        except Exception as exc:
            logger.exception("KB ingest error")
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


async def _handle_file_upload(request: Request) -> JSONResponse:
    """Handle multipart file upload."""
    from mcp_tools.tools.knowledge_base import _do_ingest

    form = await request.form()
    file = form.get("file")
    collection = form.get("collection", "auto")

    if not file:
        return JSONResponse({"ok": False, "error": "No file provided"}, status_code=400)

    filename = file.filename or "upload"
    content = await file.read()

    if not content:
        return JSONResponse({"ok": False, "error": "Empty file"}, status_code=400)

    # Write to temp file so _do_ingest can process it.
    suffix = Path(filename).suffix or ".txt"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir="/tmp") as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        result = await _do_ingest(tmp_path, collection=str(collection), file_types=None)
        return JSONResponse({"ok": True, "result": result})
    finally:
        os.unlink(tmp_path)


async def _handle_text_snippet(request: Request) -> JSONResponse:
    """Handle JSON text snippet submission."""
    from mcp_tools.tools.knowledge_base import _do_ingest

    body = await request.json()
    title = body.get("title", "").strip()
    content = body.get("content", "").strip()
    collection = body.get("collection", "snippets").strip()

    if not content:
        return JSONResponse(
            {"ok": False, "error": "content is required"}, status_code=400
        )

    # Write snippet to a temp .md file.
    md_content = f"# {title}\n\n{content}" if title else content
    with tempfile.NamedTemporaryFile(
        delete=False, suffix=".md", dir="/tmp", mode="w", encoding="utf-8"
    ) as tmp:
        tmp.write(md_content)
        tmp_path = tmp.name

    try:
        result = await _do_ingest(tmp_path, collection=collection, file_types=None)
        return JSONResponse({"ok": True, "result": result})
    finally:
        os.unlink(tmp_path)


_HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>知识库管理</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
       background: #f5f5f5; color: #333; padding: 20px; }
.container { max-width: 800px; margin: 0 auto; }
h1 { margin-bottom: 24px; color: #1a1a1a; }
.card { background: #fff; border-radius: 8px; padding: 24px;
        margin-bottom: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.1); }
.card h2 { font-size: 16px; margin-bottom: 16px; color: #555; }
label { display: block; font-size: 14px; margin-bottom: 4px; color: #666; }
input[type="text"], textarea, select {
  width: 100%; padding: 8px 12px; border: 1px solid #ddd; border-radius: 6px;
  font-size: 14px; margin-bottom: 12px; }
textarea { min-height: 120px; resize: vertical; }
input[type="file"] { margin-bottom: 12px; }
button { background: #4f46e5; color: #fff; border: none; padding: 10px 24px;
         border-radius: 6px; font-size: 14px; cursor: pointer; }
button:hover { background: #4338ca; }
button:disabled { background: #9ca3af; cursor: not-allowed; }
.status { margin-top: 12px; padding: 10px; border-radius: 6px; font-size: 14px; display: none; }
.status.ok { display: block; background: #ecfdf5; color: #065f46; border: 1px solid #a7f3d0; }
.status.err { display: block; background: #fef2f2; color: #991b1b; border: 1px solid #fecaca; }
.status.loading { display: block; background: #eff6ff; color: #1e40af; border: 1px solid #bfdbfe; }
.collections { font-size: 13px; color: #888; margin-top: 8px; }
.collections span { display: inline-block; background: #f0f0f0; padding: 2px 8px;
                    border-radius: 4px; margin: 2px 4px 2px 0; }
.tabs { display: flex; gap: 0; margin-bottom: 16px; }
.tab { padding: 8px 20px; cursor: pointer; border: 1px solid #ddd;
       background: #f9f9f9; border-radius: 6px 6px 0 0; font-size: 14px; }
.tab.active { background: #fff; border-bottom-color: #fff; font-weight: 600; }
.tab-content { display: none; }
.tab-content.active { display: block; }
</style>
</head>
<body>
<div class="container">
<h1>📚 知识库管理</h1>

<div class="card">
  <div class="collections" id="collections">加载中...</div>
</div>

<div class="card">
  <div class="tabs">
    <div class="tab active" onclick="switchTab('file')">📁 上传文件</div>
    <div class="tab" onclick="switchTab('text')">📝 文本片段</div>
  </div>

  <div id="tab-file" class="tab-content active">
    <label>选择文件（md / txt / pdf / docx）</label>
    <input type="file" id="file-input" accept=".md,.txt,.pdf,.docx,.doc">
    <label>知识库名称</label>
    <input type="text" id="file-collection" value="auto" placeholder="auto = 使用文件名">
    <button onclick="uploadFile()">上传并入库</button>
    <div id="file-status" class="status"></div>
  </div>

  <div id="tab-text" class="tab-content">
    <label>标题（可选）</label>
    <input type="text" id="text-title" placeholder="知识片段标题">
    <label>内容</label>
    <textarea id="text-content" placeholder="粘贴知识片段内容..."></textarea>
    <label>知识库名称</label>
    <input type="text" id="text-collection" value="snippets">
    <button onclick="submitText()">提交入库</button>
    <div id="text-status" class="status"></div>
  </div>
</div>
</div>

<script>
function switchTab(tab) {
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.tab-content').forEach(t => t.classList.remove('active'));
  document.querySelector(`#tab-${tab}`).classList.add('active');
  event.target.classList.add('active');
}

function setStatus(id, type, msg) {
  const el = document.getElementById(id);
  el.className = 'status ' + type;
  el.textContent = msg;
}

async function loadCollections() {
  try {
    const r = await fetch('/kb/api/collections');
    const d = await r.json();
    const el = document.getElementById('collections');
    if (d.error) { el.textContent = '无法加载: ' + d.error; return; }
    if (!d.collections.length) { el.textContent = '暂无知识库'; return; }
    el.innerHTML = '已有知识库: ' +
      d.collections.map(c => `<span>${c.name} (${c.count})</span>`).join('');
  } catch(e) {
    document.getElementById('collections').textContent = '无法连接服务';
  }
}

async function uploadFile() {
  const file = document.getElementById('file-input').files[0];
  if (!file) { setStatus('file-status', 'err', '请选择文件'); return; }
  const collection = document.getElementById('file-collection').value || 'auto';

  const fd = new FormData();
  fd.append('file', file);
  fd.append('collection', collection);

  setStatus('file-status', 'loading', '正在处理...');
  try {
    const r = await fetch('/kb/ingest', { method: 'POST', body: fd });
    const d = await r.json();
    if (d.ok) {
      setStatus('file-status', 'ok', d.result);
      loadCollections();
    } else {
      setStatus('file-status', 'err', d.error);
    }
  } catch(e) {
    setStatus('file-status', 'err', '请求失败: ' + e.message);
  }
}

async function submitText() {
  const title = document.getElementById('text-title').value;
  const content = document.getElementById('text-content').value;
  const collection = document.getElementById('text-collection').value || 'snippets';

  if (!content.trim()) { setStatus('text-status', 'err', '内容不能为空'); return; }

  setStatus('text-status', 'loading', '正在处理...');
  try {
    const r = await fetch('/kb/ingest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, content, collection }),
    });
    const d = await r.json();
    if (d.ok) {
      setStatus('text-status', 'ok', d.result);
      document.getElementById('text-content').value = '';
      document.getElementById('text-title').value = '';
      loadCollections();
    } else {
      setStatus('text-status', 'err', d.error);
    }
  } catch(e) {
    setStatus('text-status', 'err', '请求失败: ' + e.message);
  }
}

loadCollections();
</script>
</body>
</html>"""

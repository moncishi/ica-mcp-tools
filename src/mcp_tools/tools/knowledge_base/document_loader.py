"""Multi-format document loader using LangChain.

Supports: txt, docx, pdf, md files.
Uses RecursiveCharacterTextSplitter for chunking.
Reference: docs/langChain/000-rag/document_loader.py
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import List

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

logger = logging.getLogger(__name__)

# Supported extensions.
SUPPORTED_EXTENSIONS = {".txt", ".docx", ".doc", ".pdf", ".md"}

# Default splitter config.
DEFAULT_CHUNK_SIZE = 500
DEFAULT_CHUNK_OVERLAP = 50


def _table_to_markdown(table) -> str:
    """Convert a PyMuPDF Table to Markdown format string."""
    data = table.extract()
    if not data or not data[0]:
        return ""

    lines = []
    # Header row.
    header = [str(c).strip() if c else "" for c in data[0]]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join("---" for _ in header) + " |")
    # Data rows.
    for row in data[1:]:
        cells = [str(c).strip() if c else "" for c in row]
        lines.append("| " + " | ".join(cells) + " |")

    return "\n".join(lines)


def _extract_tables_from_page(page) -> list[str]:
    """Extract tables from a PDF page as Markdown strings."""
    try:
        tables = page.find_tables()
        return [_table_to_markdown(t) for t in tables]
    except Exception:
        return []


def _load_pdf(path: Path) -> List[Document]:
    """Load a PDF file, extracting both text and tables.

    Uses PyMuPDF directly for table extraction (zero model dependency),
    with PyMuPDFLoader / PyPDFLoader fallback for text extraction.
    """
    import fitz

    doc = fitz.open(str(path))
    all_docs: List[Document] = []
    page_count = len(doc)

    for page_num in range(page_count):
        page = doc[page_num]
        page_text = page.get_text().strip()

        # Build content: text first, then tables.
        parts = []
        if page_text:
            parts.append(page_text)

        tables = _extract_tables_from_page(page)
        for i, md_table in enumerate(tables):
            parts.append(f"\n\n[Table {i + 1}]\n{md_table}")
            all_docs.append(Document(
                page_content=md_table,
                metadata={
                    "source": str(path),
                    "file_type": ".pdf",
                    "filename": path.name,
                    "page": page_num + 1,
                    "source_type": "table",
                    "table_index": i,
                },
            ))

        if parts:
            text_content = "\n\n".join(parts)
            all_docs.append(Document(
                page_content=text_content,
                metadata={
                    "source": str(path),
                    "file_type": ".pdf",
                    "filename": path.name,
                    "page": page_num + 1,
                    "source_type": "text",
                },
            ))

    doc.close()
    logger.info("Loaded PDF %s: %d pages, %d docs (text + tables)", path.name, page_count, len(all_docs))
    return all_docs


def _load_docx(path: Path) -> List[Document]:
    """Load a DOCX file using Docx2txtLoader."""
    from langchain_community.document_loaders import Docx2txtLoader

    try:
        loader = Docx2txtLoader(str(path))
        docs = loader.load()
        for doc in docs:
            doc.metadata["page"] = None
        return docs
    except Exception:
        logger.warning("Docx2txtLoader failed for %s, trying text extraction fallback", path.name)
        # Fallback: try reading as ZIP and extracting document.xml
        try:
            import zipfile
            import xml.etree.ElementTree as ET

            with zipfile.ZipFile(str(path)) as z:
                xml_content = z.read("word/document.xml")
                root = ET.fromstring(xml_content)
                ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
                texts = []
                for p in root.iter(f"{{{ns['w']}}}p"):
                    para_text = "".join(
                        t.text or "" for t in p.iter(f"{{{ns['w']}}}t")
                    )
                    if para_text.strip():
                        texts.append(para_text)
                content = "\n".join(texts)
                if content.strip():
                    return [Document(
                        page_content=content,
                        metadata={"source": str(path), "file_type": ".docx", "page": None},
                    )]
        except Exception:
            logger.warning("DOCX fallback extraction also failed for %s", path.name)
        return []


def _load_text(path: Path) -> List[Document]:
    """Load a plain text file."""
    from langchain_community.document_loaders import TextLoader

    loader = TextLoader(str(path), encoding="utf-8")
    docs = loader.load()
    for doc in docs:
        doc.metadata["page"] = None
    return docs


def _load_markdown(path: Path) -> List[Document]:
    """Load a Markdown file, splitting by headers to preserve structure."""
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        content = path.read_text(encoding="latin-1")

    from langchain_text_splitters import MarkdownHeaderTextSplitter

    headers_to_split_on = [
        ("#", "H1"),
        ("##", "H2"),
        ("###", "H3"),
    ]
    splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=headers_to_split_on,
        strip_headers=False,
    )
    try:
        docs = splitter.split_text(content)
        if docs:
            return docs
    except Exception:
        pass

    # Fallback: manual read.
    return [
        Document(
            page_content=content,
            metadata={"source": str(path), "file_type": ".md", "page": None},
        )
    ]


def load_single_document(file_path: str) -> List[Document]:
    """Load a single document file by extension.

    Args:
        file_path: Absolute or relative path to the file.

    Returns:
        List of LangChain Document objects.

    Raises:
        FileNotFoundError: If the file does not exist.
    """
    path = Path(file_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    suffix = path.suffix.lower()

    try:
        if suffix == ".pdf":
            docs = _load_pdf(path)
        elif suffix in (".docx", ".doc"):
            docs = _load_docx(path)
        elif suffix == ".md":
            docs = _load_markdown(path)
        elif suffix == ".txt":
            docs = _load_text(path)
        else:
            # Fallback: try as text.
            docs = _load_text(path)

        # Inject unified metadata.
        for doc in docs:
            doc.metadata.setdefault("source", str(path))
            doc.metadata.setdefault("file_type", suffix)
            doc.metadata.setdefault("filename", path.name)

        logger.info("Loaded %s: %d chunks", path.name, len(docs))
        return docs

    except Exception:
        logger.exception("Failed to load %s", path.name)
        return []


def load_directory(
    directory: str,
    file_types: set[str] | None = None,
) -> List[Document]:
    """Load all supported documents from a directory recursively.

    Args:
        directory: Path to scan.
        file_types: Set of extensions to include (e.g. {'.md', '.txt'}).
                    None means all supported types.

    Returns:
        List of all loaded Document objects.
    """
    base = Path(directory).resolve()
    if not base.exists():
        logger.warning("Directory not found: %s", directory)
        return []

    extensions = file_types or SUPPORTED_EXTENSIONS
    all_docs: List[Document] = []

    for path in sorted(base.rglob("*")):
        if path.is_file() and path.suffix.lower() in extensions:
            docs = load_single_document(str(path))
            all_docs.extend(docs)

    logger.info("Loaded %d chunks from %s", len(all_docs), directory)
    return all_docs


def split_documents(
    documents: List[Document],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> List[Document]:
    """Split documents into chunks using RecursiveCharacterTextSplitter.

    Args:
        documents: List of LangChain Documents.
        chunk_size: Maximum chunk size in characters.
        chunk_overlap: Overlap between chunks.

    Returns:
        List of chunked Documents.
    """
    if not documents:
        return []

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        length_function=len,
        separators=["\n\n", "\n", "。", "；", " ", ""],
    )

    splits = splitter.split_documents(documents)
    logger.info("Split %d docs into %d chunks", len(documents), len(splits))
    return splits

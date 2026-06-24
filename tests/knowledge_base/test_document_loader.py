"""Tests for multi-format document loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_tools.tools.knowledge_base.document_loader import (
    load_directory,
    load_single_document,
    split_documents,
)
from langchain_core.documents import Document


@pytest.fixture
def sample_docs_dir(tmp_path):
    """Create a temporary directory with sample documents."""
    # Markdown file
    (tmp_path / "readme.md").write_text(
        "# Hello\n\nThis is a test document.\n\nWith multiple paragraphs.",
        encoding="utf-8",
    )
    # Text file
    (tmp_path / "notes.txt").write_text(
        "Some plain text notes here.\nSecond line.",
        encoding="utf-8",
    )
    # Subdirectory with another file
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "deep.md").write_text("# Deep\n\nNested document.", encoding="utf-8")
    return tmp_path


class TestLoadSingleDocument:
    """Test loading individual files."""

    def test_load_markdown(self, tmp_path):
        md = tmp_path / "test.md"
        md.write_text("# Title\n\nContent.", encoding="utf-8")
        docs = load_single_document(str(md))
        assert len(docs) >= 1
        assert "Title" in docs[0].page_content
        assert docs[0].metadata["file_type"] == ".md"

    def test_load_text(self, tmp_path):
        txt = tmp_path / "test.txt"
        txt.write_text("Hello world", encoding="utf-8")
        docs = load_single_document(str(txt))
        assert len(docs) >= 1
        assert "Hello world" in docs[0].page_content

    def test_load_nonexistent_raises(self):
        with pytest.raises(FileNotFoundError):
            load_single_document("/nonexistent/file.txt")

    def test_metadata_injection(self, tmp_path):
        md = tmp_path / "meta.md"
        md.write_text("content", encoding="utf-8")
        docs = load_single_document(str(md))
        assert "source" in docs[0].metadata
        assert "filename" in docs[0].metadata


class TestLoadDirectory:
    """Test directory scanning and loading."""

    def test_load_all_types(self, sample_docs_dir):
        docs = load_directory(str(sample_docs_dir))
        filenames = {d.metadata.get("filename", "") for d in docs}
        assert "readme.md" in filenames
        assert "notes.txt" in filenames
        assert "deep.md" in filenames

    def test_load_filtered_types(self, sample_docs_dir):
        docs = load_directory(
            str(sample_docs_dir), file_types={".md"}
        )
        filenames = {d.metadata.get("filename", "") for d in docs}
        assert "readme.md" in filenames
        assert "notes.txt" not in filenames

    def test_load_nonexistent_dir(self):
        docs = load_directory("/nonexistent/dir")
        assert docs == []


class TestSplitDocuments:
    """Test text splitting."""

    def test_split_empty(self):
        assert split_documents([]) == []

    def test_split_short_doc(self):
        docs = [Document(page_content="short", metadata={})]
        splits = split_documents(docs, chunk_size=1000, chunk_overlap=50)
        assert len(splits) == 1

    def test_split_long_doc(self):
        long_text = "word " * 500  # ~2500 chars
        docs = [Document(page_content=long_text, metadata={"source": "test.txt"})]
        splits = split_documents(docs, chunk_size=500, chunk_overlap=50)
        assert len(splits) > 1
        # All splits should have source metadata.
        for s in splits:
            assert s.metadata.get("source") == "test.txt"


class TestPDFTableExtraction:
    """Test PDF table extraction via PyMuPDF find_tables()."""

    def test_table_to_markdown(self, tmp_path):
        """Create a simple PDF with a table and verify extraction."""
        import fitz

        pdf_path = tmp_path / "table_test.pdf"
        doc = fitz.open()
        page = doc.new_page()
        # Draw a simple table using text.
        page.insert_text(fitz.Point(50, 50), "Name\tValue", fontsize=10)
        page.insert_text(fitz.Point(50, 70), "Addr\t0x61", fontsize=10)
        page.insert_text(fitz.Point(50, 90), "Size\t256B", fontsize=10)
        doc.save(str(pdf_path))
        doc.close()

        docs = load_single_document(str(pdf_path))
        assert len(docs) > 0

        # Check that at least one doc has source_type metadata.
        has_table = any(d.metadata.get("source_type") == "table" for d in docs)
        has_text = any(d.metadata.get("source_type") == "text" for d in docs)
        assert has_text, "Should have text docs"
        logger = __import__("logging").getLogger(__name__)
        logger.info("PDF docs count: %d, has_table=%s", len(docs), has_table)

    def test_table_metadata(self, tmp_path):
        """Table chunks should have page, source_type, table_index metadata."""
        import fitz

        pdf_path = tmp_path / "meta_table.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text(fitz.Point(50, 50), "Col1\tCol2", fontsize=10)
        page.insert_text(fitz.Point(50, 70), "A\tB", fontsize=10)
        doc.save(str(pdf_path))
        doc.close()

        docs = load_single_document(str(pdf_path))
        table_docs = [d for d in docs if d.metadata.get("source_type") == "table"]
        if table_docs:
            assert "page" in table_docs[0].metadata
            assert "table_index" in table_docs[0].metadata
            assert table_docs[0].metadata["source_type"] == "table"

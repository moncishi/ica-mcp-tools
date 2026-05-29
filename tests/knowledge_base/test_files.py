"""Tests for KB file operations — list, read, append, path traversal."""

from __future__ import annotations

import pytest

from mcp_tools.tools.knowledge_base.files import (
    append_file,
    list_files,
    read_file,
)


def test_list_files_directory_not_found(tmp_path):
    """list_files with nonexistent base_dir returns error message (covers FileNotFoundError)."""
    tree = list_files(".", base_dir=str(tmp_path / "nonexistent"))
    assert "Directory not found" in tree


def test_list_files_not_a_directory(tmp_path):
    """list_files on a file returns error message."""
    f = tmp_path / "afile.txt"
    f.write_text("content")
    tree = list_files("afile.txt", base_dir=str(tmp_path))
    assert "Not a directory" in tree


def test_list_files_empty(tmp_path):
    """list_files on empty dir returns just the dir header."""
    tree = list_files(".", base_dir=str(tmp_path))
    assert str(tmp_path) in tree


def test_list_files_with_files(tmp_path):
    """list_files shows files in tree format."""
    (tmp_path / "a.md").write_text("# A")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.md").write_text("# B")

    tree = list_files(".", base_dir=str(tmp_path))
    assert "a.md" in tree
    assert "sub" in tree
    assert "b.md" in tree


def test_list_file_depth_limit(tmp_path):
    """list_files respects max depth."""
    d = tmp_path / "l1" / "l2" / "l3" / "l4" / "l5"
    d.mkdir(parents=True)
    (d / "deep.txt").write_text("deep")

    tree = list_files(".", base_dir=str(tmp_path), max_depth=3)
    # Should not show l4 or deeper.
    assert "l4" not in tree


def test_read_file_is_directory(tmp_path):
    """read_file on a directory raises IsADirectoryError."""
    (tmp_path / "subdir").mkdir()
    with pytest.raises(IsADirectoryError, match="Not a file"):
        read_file("subdir", base_dir=str(tmp_path))


def test_read_file_latin1_fallback(tmp_path):
    """read_file falls back to latin-1 for non-UTF-8 content."""
    f = tmp_path / "latin1.txt"
    # Write latin-1 bytes (0xFF is invalid UTF-8)
    f.write_bytes(b"\xff\xfe\x00\x68\x00\x69")
    content = read_file("latin1.txt", base_dir=str(tmp_path))
    assert content  # should not raise


def test_read_file(tmp_path):
    """read_file returns file content."""
    f = tmp_path / "test.txt"
    f.write_text("hello world", encoding="utf-8")

    content = read_file("test.txt", base_dir=str(tmp_path))
    assert content == "hello world"


def test_read_file_not_found(tmp_path):
    """read_file on missing file raises FileNotFoundError."""
    with pytest.raises(FileNotFoundError, match="not found"):
        read_file("nonexistent.txt", base_dir=str(tmp_path))


def test_read_file_traversal_denied(tmp_path):
    """read_file with path traversal raises PermissionError."""
    with pytest.raises(PermissionError, match="traversal"):
        read_file("../../../etc/passwd", base_dir=str(tmp_path))


def test_append_file(tmp_path):
    """append_file adds content to existing file."""
    f = tmp_path / "log.txt"
    f.write_text("line1\n")

    result = append_file("log.txt", "line2\n", base_dir=str(tmp_path))
    assert "Appended" in result
    assert f.read_text() == "line1\nline2\n"


def test_append_file_creates_new(tmp_path):
    """append_file creates file if it doesn't exist."""
    result = append_file("new.txt", "content", base_dir=str(tmp_path))
    assert "Appended" in result
    assert (tmp_path / "new.txt").read_text() == "content"


def test_append_file_traversal_denied(tmp_path):
    """append_file guards against path traversal."""
    with pytest.raises(PermissionError, match="traversal"):
        append_file("../../../etc/hack", "bad", base_dir=str(tmp_path))


def test_append_file_too_large(tmp_path):
    """append_file rejects content > 1 MB."""
    huge = "x" * (1024 * 1024 + 1)
    with pytest.raises(ValueError, match="too large"):
        append_file("big.txt", huge, base_dir=str(tmp_path))

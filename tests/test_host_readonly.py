"""Unit tests for read-only host filesystem & process inspection tools."""

from __future__ import annotations

import hashlib
import sys
import types
from unittest.mock import MagicMock

import pytest

from mcp_tools.config import AppConfig
from mcp_tools.tools.host_readonly import (
    file_info_sync,
    list_directory_sync,
    list_processes_sync,
    read_file_sync,
    resolve_readonly_path,
    search_content_sync,
    search_files_sync,
)


def _cfg(staging_dir, extra_dirs=None) -> AppConfig:
    return AppConfig(staging_dir=str(staging_dir), readonly_allowed_dirs=list(extra_dirs or []))


def test_resolve_readonly_path_enforces_whitelist(tmp_path):
    work = tmp_path / "work"
    extra = tmp_path / "firmware"
    outside = tmp_path / "secret"
    work.mkdir()
    extra.mkdir()
    outside.mkdir()

    cfg = _cfg(work, [str(extra)])
    assert resolve_readonly_path("", cfg) == work.resolve()
    assert resolve_readonly_path("sub/a.log", cfg) == (work / "sub" / "a.log").resolve()
    assert resolve_readonly_path(str(extra / "img.bin"), cfg) == (extra / "img.bin").resolve()

    with pytest.raises(ValueError, match="outside allowed"):
        resolve_readonly_path("../secret/key.txt", cfg)

    with pytest.raises(ValueError, match="outside allowed"):
        resolve_readonly_path(str(outside / "key.txt"), cfg)


def test_list_directory_depth_and_hidden(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "serial.log").write_text("boot\n", encoding="utf-8")
    (tmp_path / ".hidden").write_text("x", encoding="utf-8")
    (tmp_path / "fw.bin").write_bytes(b"\x00\x01\x02")

    cfg = _cfg(tmp_path)
    res1 = list_directory_sync(cfg, max_depth=1)
    names1 = [e["name"] for e in res1["entries"]]
    assert names1 == ["logs", "fw.bin"]
    assert ".hidden" not in names1

    res2 = list_directory_sync(cfg, max_depth=2, include_hidden=True)
    names2 = [e["name"] for e in res2["entries"]]
    assert "logs/serial.log" in names2
    assert ".hidden" in names2


def test_read_file_offset_limit_tail_and_binary_rejection(tmp_path):
    log = tmp_path / "boot.log"
    log.write_text("\n".join(f"line {i}" for i in range(1, 21)) + "\n", encoding="utf-8")
    bin_file = tmp_path / "fw.bin"
    bin_file.write_bytes(b"\x7fELF\x00\x01\x02\x03")

    cfg = _cfg(tmp_path)
    page = read_file_sync(cfg, "boot.log", offset=5, limit=3)
    assert page["start_line"] == 5
    assert page["end_line"] == 7
    assert page["total_lines"] == 20
    assert page["has_more"] is True
    assert page["content"] == "line 5\nline 6\nline 7"

    tailed = read_file_sync(cfg, "boot.log", tail=4)
    assert tailed["start_line"] == 17
    assert tailed["end_line"] == 20
    assert tailed["content"] == "line 17\nline 18\nline 19\nline 20"

    with pytest.raises(ValueError, match="binary file"):
        read_file_sync(cfg, "fw.bin")


def test_search_files_and_search_content(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "a.log").write_text(
        "U-Boot 2024\nKernel panic - not syncing\nRebooting...\n", encoding="utf-8"
    )
    (tmp_path / "logs" / "b.bin").write_bytes(b"\x00\x00Kernel panic\x00")
    (tmp_path / "fw.bin").write_bytes(b"1234")

    cfg = _cfg(tmp_path)
    found_files = search_files_sync(cfg, "*.bin")
    assert sorted(m["path"] for m in found_files["matches"]) == ["fw.bin", "logs/b.bin"]

    found_text = search_content_sync(
        cfg, r"kernel\s+panic", is_regex=True, ignore_case=True, context_lines=1
    )
    # Binary file logs/b.bin must be skipped
    assert found_text["count"] == 1
    hit = found_text["matches"][0]
    assert hit["file"] == "logs/a.log"
    assert hit["line"] == 2
    assert len(hit["context"]) == 3


def test_file_info_with_hashes(tmp_path):
    fw = tmp_path / "firmware.bin"
    payload = b"ica-firmware-payload-12345"
    fw.write_bytes(payload)

    cfg = _cfg(tmp_path)
    info = file_info_sync(cfg, "firmware.bin", include_hash=True)
    assert info["type"] == "file"
    assert info["size"] == len(payload)
    assert info["md5"] == hashlib.md5(payload).hexdigest()
    assert info["sha256"] == hashlib.sha256(payload).hexdigest()


def test_list_processes_filters_by_name(monkeypatch):
    fake_psutil = types.ModuleType("psutil")

    class _FakeProc:
        def __init__(self, pid, name, status, cmdline):
            self.info = {
                "pid": pid,
                "name": name,
                "status": status,
                "cmdline": cmdline,
            }

    fake_psutil.NoSuchProcess = Exception
    fake_psutil.AccessDenied = Exception
    fake_psutil.ZombieProcess = Exception
    fake_psutil.process_iter = lambda _attrs: [
        _FakeProc(100, "tftpd32.exe", "running", ["C:\\tftpd32.exe"]),
        _FakeProc(200, "python.exe", "running", ["python", "-m", "mcp_tools.server"]),
    ]
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)

    res = list_processes_sync(name_filter="tftp")
    assert res["count"] == 1
    assert res["processes"][0]["pid"] == 100
    assert res["processes"][0]["name"] == "tftpd32.exe"


def test_project_dir_becomes_default_readonly_root(tmp_path):
    staging = tmp_path / "staging"
    project = tmp_path / "my_project"
    staging.mkdir()
    project.mkdir()
    (project / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (staging / "fw.bin").write_bytes(b"\x00\x01\x02")

    cfg = AppConfig(project_dir=str(project), staging_dir=str(staging))

    # Empty and relative paths resolve inside project_dir
    assert resolve_readonly_path("", cfg) == project.resolve()
    assert resolve_readonly_path("main.py", cfg) == (project / "main.py").resolve()
    listed = list_directory_sync(cfg)
    assert [e["name"] for e in listed["entries"]] == ["main.py"]

    # staging_dir remains accessible via absolute path
    assert resolve_readonly_path(str(staging / "fw.bin"), cfg) == (staging / "fw.bin").resolve()

    # Empty project_dir falls back to staging_dir
    fallback_cfg = AppConfig(project_dir="", staging_dir=str(staging))
    assert resolve_readonly_path("", fallback_cfg) == staging.resolve()

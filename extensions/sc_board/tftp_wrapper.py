"""TFTPD32 process wrapper — start/stop/inspect the TFTP server.

搬自 auto_upgrade_tool 的 ``tftpd32_wrapper.py``（删除 ``__main__`` 块）。
依赖 ``tftpd32.exe`` 与 ``Tftpd32.ini`` 位于同一目录（``config.tftpd32_dir``）。
"""

from __future__ import annotations

import codecs
import configparser
import locale
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

_INI_LOCK = threading.Lock()


def _ansi_encoding() -> str:
    """Return the system ANSI codec used by native Win32 apps like tftpd32.exe."""
    if sys.platform == "win32":
        return "mbcs"
    enc = locale.getpreferredencoding(False) or "utf-8"
    try:
        codecs.lookup(enc)
    except LookupError:
        return "utf-8"
    # On UTF-8 POSIX machines running unit tests for Chinese Windows INI files,
    # gbk keeps GBK round-trip compatibility when ASCII/Chinese paths are used.
    return "gbk" if enc.lower().startswith("utf") else enc


class TFTPD32Wrapper:
    """TFTPD32 TFTP server wrapper."""

    def __init__(self, exe_path: str | Path) -> None:
        """
        Args:
            exe_path: Directory containing ``tftpd32.exe`` and ``Tftpd32.ini``.
        """
        self.exe_path = Path(exe_path)
        self.tftpd32_exe = self.exe_path / "tftpd32.exe"
        self.ini_file = self.exe_path / "Tftpd32.ini"
        self.process: subprocess.Popen | None = None

        if not self.tftpd32_exe.exists():
            raise FileNotFoundError(f"tftpd32.exe not found at {self.tftpd32_exe}")
        if not self.ini_file.exists():
            raise FileNotFoundError(f"Tftpd32.ini not found at {self.ini_file}")

    def set_directory(self, directory: str) -> bool:
        """Set the TFTP root directory in ``Tftpd32.ini`` (BOM-free ANSI)."""
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)
            ansi_enc = _ansi_encoding()

            with _INI_LOCK:
                raw = self.ini_file.read_bytes()
                decoded: str | None = None
                for enc in ("utf-8-sig", ansi_enc, "gbk", "utf-8"):
                    try:
                        decoded = raw.decode(enc)
                        break
                    except (UnicodeDecodeError, LookupError):
                        continue
                if decoded is None:
                    decoded = raw.decode(ansi_enc, errors="replace")

                config = configparser.ConfigParser(strict=False)
                config.read_string(decoded)

                if "TFTPD32" not in config:
                    config["TFTPD32"] = {}
                config["TFTPD32"]["basedirectory"] = directory

                # Write BOM-free ANSI/MBCS: tftpd32.exe is a Win32 ANSI app and
                # needs the active codepage (e.g. GBK on zh-CN Windows) for
                # non-ASCII directory names without a UTF-8 BOM prefix.
                try:
                    with open(self.ini_file, "w", encoding=ansi_enc) as configfile:
                        config.write(configfile)
                except UnicodeEncodeError:
                    with open(self.ini_file, "w", encoding="utf-8") as configfile:
                        config.write(configfile)

            return True
        except (OSError, UnicodeDecodeError, configparser.Error):
            return False

    def process_pids(self) -> set[int]:
        """Return PIDs of our managed process and any active ``tftpd32.exe``."""
        pids: set[int] = set()
        if self.process is not None and self.process.poll() is None:
            pids.add(self.process.pid)
        for proc in self._iter_tftpd32_processes():
            pids.add(proc.pid)
        return pids

    @staticmethod
    def _iter_tftpd32_processes():
        for proc in psutil.process_iter(["name"]):
            try:
                if proc.info["name"] == "tftpd32.exe":
                    yield proc
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

    def is_running(self) -> bool:
        """Return True when a ``tftpd32.exe`` process exists."""
        return next(self._iter_tftpd32_processes(), None) is not None

    def stop_existing(self) -> None:
        """Kill any already-running TFTPD32 instance."""
        for proc in self._iter_tftpd32_processes():
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

    def start(self, directory: str) -> bool:
        """Start TFTPD32 serving *directory*; returns True when it is up."""
        if self.is_running():
            self.stop_existing()
            time.sleep(1)

        if not self.set_directory(directory):
            return False

        try:
            self.process = subprocess.Popen(
                [str(self.tftpd32_exe)], cwd=str(self.exe_path)
            )
        except OSError:
            return False
        time.sleep(2)  # wait for startup
        return self.is_running()

    def stop(self) -> None:
        """Stop TFTPD32 (our instance first, then any leftover)."""
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()

        self.stop_existing()
        time.sleep(1)  # tftpd32 may need a beat to fully exit
        if self.is_running():
            self.stop_existing()

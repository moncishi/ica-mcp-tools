"""TFTPD32 process wrapper — start/stop/inspect the TFTP server.

搬自 auto_upgrade_tool 的 ``tftpd32_wrapper.py``（删除 ``__main__`` 块）。
依赖 ``tftpd32.exe`` 与 ``Tftpd32.ini`` 位于同一目录（``config.tftpd32_dir``）。
"""

from __future__ import annotations

import configparser
import subprocess
import time
from pathlib import Path

import psutil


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
        """Set the TFTP root directory in ``Tftpd32.ini``."""
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)

            config = configparser.ConfigParser(strict=False)
            # utf-8-sig tolerates a BOM and plain ASCII; without an explicit
            # encoding configparser uses the locale codec (GBK on zh-CN),
            # which raises UnicodeDecodeError on a UTF-8 ini.
            config.read(self.ini_file, encoding="utf-8-sig")

            if "TFTPD32" not in config:
                config["TFTPD32"] = {}
            config["TFTPD32"]["basedirectory"] = directory

            # Write WITHOUT a BOM: tftpd32.exe reads this ini as ANSI and
            # a leading BOM would hide the [TFTPD32] section header.
            with open(self.ini_file, "w", encoding="utf-8") as configfile:
                config.write(configfile)

            return True
        except (OSError, UnicodeDecodeError, configparser.Error):
            return False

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

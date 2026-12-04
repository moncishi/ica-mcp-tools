"""Unified per-instance, per-connection interaction and agent audit logger.

Layout under ``<staging_dir>/logs/``:
  - One primary file per active server instance + normalized connection ID:
    ``<instance_id>_<normalized_cid>.log`` (e.g. ``20261126_153500_1234_serial_COM3.log``)
  - One audit file per server instance:
    ``<instance_id>_audit.log``
  - Size-bounded rotation (default 50 MB, up to 5 backups) prevents high-baud
    streams from exhausting disk space while keeping single-file chronological
    history per session.

Note: Raw serial ``capture_file`` remains untouched as pure unformatted RX bytes.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_MAX_LOG_BYTES = 50 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 5

_SENSITIVE_KEY_MARKERS = (
    "password",
    "token",
    "secret",
    "private_key",
    "api_key",
)

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")


def normalize_connection_id(connection_id: str) -> str:
    """Turn a connection ID like ``serial://COM3`` into a safe filename stem."""
    text = (connection_id or "").strip()
    if "://" in text:
        scheme, rest = text.split("://", 1)
        text = f"{scheme}_{rest}"
    cleaned = _SAFE_STEM_RE.sub("_", text).strip("_")
    return cleaned or "unknown"


def redact_sensitive(value: Any) -> Any:
    """Return a copy of *value* with secrets masked as ``***``."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_low = str(k).lower()
            if any(marker in key_low for marker in _SENSITIVE_KEY_MARKERS):
                out[k] = "***" if v not in ("", None) else v
            else:
                out[k] = redact_sensitive(v)
        return out
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    return value


def _format_text(text: str) -> str:
    """Keep logs single-line/readable without mangling UTF-8."""
    return (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\x00", "\\x00")
    )


class InteractionLogManager:
    """Thread-safe writer for per-connection interaction logs & agent audit."""

    def __init__(
        self,
        staging_dir: str | Path = "",
        *,
        instance_id: str | None = None,
        max_bytes: int = DEFAULT_MAX_LOG_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
    ) -> None:
        self._lock = threading.Lock()
        self._staging_dir = Path(staging_dir) if staging_dir else None
        self._instance_id = instance_id or (
            f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
        )
        self._max_bytes = max_bytes
        self._backup_count = backup_count
        self._rx_line_bufs: dict[str, str] = {}
        self._last_client_id: str = "anonymous"

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def last_client_id(self) -> str:
        with self._lock:
            return self._last_client_id

    def configure(
        self,
        staging_dir: str | Path,
        *,
        instance_id: str | None = None,
        max_bytes: int | None = None,
        backup_count: int | None = None,
    ) -> None:
        with self._lock:
            self._staging_dir = Path(staging_dir) if staging_dir else None
            self._instance_id = instance_id or (
                f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
            )
            if max_bytes is not None:
                self._max_bytes = max_bytes
            if backup_count is not None:
                self._backup_count = backup_count
            self._rx_line_bufs.clear()
            self._last_client_id = "anonymous"

    def logs_dir(self) -> Path | None:
        if self._staging_dir is None:
            return None
        return self._staging_dir / "logs"

    def connection_log_path(self, connection_id: str) -> Path | None:
        base = self.logs_dir()
        if base is None:
            return None
        stem = normalize_connection_id(connection_id)
        return base / f"{self._instance_id}_{stem}.log"

    def audit_log_path(self) -> Path | None:
        base = self.logs_dir()
        if base is None:
            return None
        return base / f"{self._instance_id}_audit.log"

    def _rotate_if_needed(self, path: Path, incoming_bytes: int) -> None:
        if self._max_bytes <= 0 or not path.exists():
            return
        try:
            current = path.stat().st_size
        except OSError:
            return
        if current + incoming_bytes <= self._max_bytes:
            return

        for idx in range(self._backup_count, 0, -1):
            src = path if idx == 1 else Path(f"{path}.{idx - 1}")
            dst = Path(f"{path}.{idx}")
            if src.exists():
                try:
                    os.replace(src, dst)
                except OSError:
                    pass

    def _write_line(self, path: Path | None, line: str) -> None:
        if path is None:
            return
        payload = (line + "\n").encode("utf-8", errors="replace")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed(path, len(payload))
            with open(path, "ab") as fh:
                fh.write(payload)
        except OSError:
            logger.debug("Failed writing interaction log %s", path, exc_info=True)

    @staticmethod
    def _timestamp() -> str:
        now = datetime.now()
        return f"{now.strftime('%Y-%m-%d %H:%M:%S')}.{now.microsecond // 1000:03d}"

    def _flush_rx_unlocked(self, protocol: str, connection_id: str) -> None:
        buf_key = f"{protocol}:{connection_id}"
        pending = self._rx_line_bufs.pop(buf_key, "")
        if not pending:
            return
        path = self.connection_log_path(connection_id)
        ts = self._timestamp()
        tag = f"[{protocol.upper()} RX]"
        for ln in pending.split("\n"):
            if ln != "":
                self._write_line(path, f"{ts} {tag} {ln}")

    def log_event(
        self,
        protocol: str,
        connection_id: str,
        kind: str,
        text: str,
    ) -> None:
        """Append a non-streaming event (TX / CMD / EVENT / SHELL ...) cleanly."""
        if not connection_id:
            return
        clean = _format_text(text)
        with self._lock:
            self._flush_rx_unlocked(protocol, connection_id)
            path = self.connection_log_path(connection_id)
            ts = self._timestamp()
            tag = f"[{protocol.upper()} {kind.upper()}]"
            lines = clean.split("\n") or [""]
            if len(lines) > 1 and lines[-1] == "":
                lines = lines[:-1]
            for ln in lines:
                self._write_line(path, f"{ts} {tag} {ln}")

    def log_rx_chunk(
        self,
        protocol: str,
        connection_id: str,
        raw_bytes: bytes,
    ) -> None:
        """Buffer streaming RX bytes into readable line-oriented log records."""
        if not connection_id or not raw_bytes:
            return
        decoded = _format_text(raw_bytes.decode("utf-8", errors="replace"))
        buf_key = f"{protocol}:{connection_id}"
        with self._lock:
            combined = self._rx_line_bufs.get(buf_key, "") + decoded
            if "\n" in combined:
                lines = combined.split("\n")
                self._rx_line_bufs[buf_key] = lines[-1]
                path = self.connection_log_path(connection_id)
                ts = self._timestamp()
                tag = f"[{protocol.upper()} RX]"
                for ln in lines[:-1]:
                    self._write_line(path, f"{ts} {tag} {ln}")
            elif len(combined) >= 4096:
                self._rx_line_bufs[buf_key] = ""
                path = self.connection_log_path(connection_id)
                self._write_line(
                    path, f"{self._timestamp()} [{protocol.upper()} RX] {combined}"
                )
            else:
                self._rx_line_bufs[buf_key] = combined

    def flush_rx(self, protocol: str, connection_id: str) -> None:
        """Flush any partial RX line held for *connection_id*."""
        if not connection_id:
            return
        with self._lock:
            self._flush_rx_unlocked(protocol, connection_id)

    def record_audit(
        self,
        client_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        connection_id: str = "",
        status: str = "ok",
    ) -> None:
        """Record an MCP tool invocation with sensitive arguments redacted."""
        cid_clean = (client_id or "").strip() or "anonymous"
        safe_args = redact_sensitive(arguments or {})
        args_json = json.dumps(safe_args, ensure_ascii=False, separators=(",", ":"))
        conn_part = f" cid={connection_id}" if connection_id else ""
        line = (
            f"{self._timestamp()} [AUDIT] client={cid_clean} tool={tool_name}"
            f"{conn_part} status={status} args={args_json}"
        )
        with self._lock:
            self._last_client_id = cid_clean
            self._write_line(self.audit_log_path(), line)


_manager = InteractionLogManager()


def get_interaction_logger() -> InteractionLogManager:
    """Return the process-wide InteractionLogManager."""
    return _manager


def init_interaction_logs(
    staging_dir: str | Path,
    *,
    instance_id: str | None = None,
    max_bytes: int | None = None,
    backup_count: int | None = None,
) -> InteractionLogManager:
    """Configure the process-wide interaction logger for a server instance."""
    _manager.configure(
        staging_dir,
        instance_id=instance_id,
        max_bytes=max_bytes,
        backup_count=backup_count,
    )
    return _manager

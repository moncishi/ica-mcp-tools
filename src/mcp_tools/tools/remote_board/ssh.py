"""SSH (paramiko) connection implementing ProtocolConnection.

Uses a shared ``ThreadPoolExecutor`` and per-connection ``asyncio.Lock``
for thread safety.  All paramiko operations are offloaded via
``asyncio.to_thread()``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from uuid import uuid4

import paramiko
from scp import SCPClient

from mcp_tools.shared.interaction_log import get_interaction_logger
from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    ProtocolConnection,
    TransferResult,
    expand_escapes,
    normalize_newlines,
)

logger = logging.getLogger(__name__)


class _CommandTimeout(TimeoutError):
    """Command hit the deadline without an exit status.

    Carries whatever stdout/stderr had been read before the deadline so the
    caller can surface the partial output instead of just an error string.
    """

    def __init__(self, out: bytes, err: bytes) -> None:
        super().__init__("command timed out")
        self.out = out
        self.err = err


def _load_private_key(path: str) -> paramiko.PKey | None:
    """Load a private key for key-based auth, or None when not configured.

    Returns None (rather than raising) when the file cannot be parsed, so the
    caller falls through to password auth instead of failing the connect.
    """
    if not path:
        return None
    candidates = (
        paramiko.RSAKey,
        paramiko.Ed25519Key,
        paramiko.ECDSAKey,
    )
    last_error: Exception | None = None
    for key_type in candidates:
        try:
            return key_type.from_private_key_file(path)
        except paramiko.PasswordRequiredException as exc:
            last_error = exc  # encrypted key without passphrase: give up
            break
        except (paramiko.SSHException, OSError, ValueError) as exc:
            last_error = exc
            continue
    logger.warning("SSH: could not load private key %s (%s)", path, last_error)
    return None


def _authenticate_transport(
    transport: paramiko.Transport,
    config: ConnectionConfig,
    pkey: paramiko.PKey | None = None,
) -> None:
    """Authenticate an already-started Paramiko Transport.

    Supports:
    - Private key auth (with optional fallback to non-empty password)
    - Standard non-empty password auth
    - Passwordless login (e.g. OpenWrt / Dropbear root without password):
      tries ``auth_none`` -> empty ``auth_password("", "")`` ->
      empty ``keyboard-interactive``.
    """
    username = config.username
    if pkey is not None:
        try:
            transport.auth_publickey(username, pkey)
            return
        except paramiko.AuthenticationException:
            if not config.password:
                raise

    if config.password:
        transport.auth_password(username, config.password)
        return

    # Passwordless path (username only, no password / no private key)
    last_exc: Exception | None = None
    attempts = (
        ("none", lambda: transport.auth_none(username)),
        ("empty-password", lambda: transport.auth_password(username, "")),
        (
            "keyboard-interactive",
            lambda: transport.auth_interactive(
                username, lambda _title, _instr, prompts: ["" for _ in prompts]
            ),
        ),
    )
    for method_name, fn in attempts:
        try:
            fn()
            if transport.is_authenticated():
                logger.info("SSH: passwordless auth succeeded via %s for %s", method_name, username)
                return
        except paramiko.AuthenticationException as exc:
            last_exc = exc
            logger.debug("SSH: passwordless auth %s rejected: %s", method_name, exc)

    if last_exc is not None:
        raise last_exc
    raise paramiko.AuthenticationException(
        f"SSH passwordless authentication failed for user {username!r}"
    )


class SSHConnection(ProtocolConnection):
    """Paramiko SSH connection with per-connection lock."""

    def __init__(self) -> None:
        self._client: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None
        self._shell: paramiko.Channel | None = None
        self._config: ConnectionConfig | None = None
        self._timeout = 30.0
        self._lock = asyncio.Lock()
        self.connection_lost = False

    def _interaction_cid(self) -> str:
        if self._config is not None and self._config.host:
            return f"ssh://{self._config.host}:{self._config.port}"
        return ""

    def is_transport_dead(self) -> bool:
        """Return True if the SSH client or underlying transport has closed."""
        if self.connection_lost or self._client is None:
            return True
        transport = self._client.get_transport()
        return bool(transport is not None and not transport.is_active())

    def _mark_lost_if_dead(self) -> None:
        if self._client is None:
            self.connection_lost = True
            return
        transport = self._client.get_transport()
        if transport is not None and not transport.is_active():
            self.connection_lost = True

    async def connect(self, config: ConnectionConfig) -> None:
        self._config = config
        self._timeout = config.timeout
        self.connection_lost = False

        def _attach_transport(transport: paramiko.Transport) -> paramiko.SSHClient:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client._transport = transport
            client._policy = paramiko.AutoAddPolicy()
            client._host_keys = client._system_host_keys
            client._connected = True
            transport.set_keepalive(30)
            return client

        def _connect():
            # Configure transport with compatible algorithms for dropbear (OpenWrt)
            transport = paramiko.Transport((config.host, config.port))
            transport.local_version = "SSH-2.0-OpenSSH_8.9"

            # Disable algorithms that might not be supported by dropbear
            transport.disabled_algorithms = {
                'pubkeys': ['rsa-sha2-256', 'rsa-sha2-512'],
                'kex': ['ecdh-sha2-nistp256', 'ecdh-sha2-nistp384', 'ecdh-sha2-nistp521'],
            }

            try:
                transport.start_client(timeout=config.timeout)
                _authenticate_transport(
                    transport, config, pkey=_load_private_key(config.private_key)
                )
            except Exception:
                transport.close()
                raise

            return _attach_transport(transport)

        def _connect_simple():
            """Fallback: simple connect without custom transport config."""
            if not config.password and not config.private_key:
                transport = paramiko.Transport((config.host, config.port))
                try:
                    transport.start_client(timeout=config.timeout)
                    _authenticate_transport(transport, config, pkey=None)
                except Exception:
                    transport.close()
                    raise
                return _attach_transport(transport)

            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(
                hostname=config.host,
                port=config.port,
                username=config.username,
                password=config.password or None,
                key_filename=config.private_key or None,
                timeout=config.timeout,
                look_for_keys=False,
                allow_agent=False,
            )
            client.get_transport().set_keepalive(30)
            return client

        # Try with compatible transport first, fallback to simple connect
        try:
            self._client = await asyncio.to_thread(_connect)
            logger.info("SSH: connected to %s:%d (compatible mode)", config.host, config.port)
        except Exception as e:
            logger.warning("SSH: compatible connect failed, trying simple mode: %s", e)
            try:
                self._client = await asyncio.to_thread(_connect_simple)
                logger.info("SSH: connected to %s:%d (simple mode)", config.host, config.port)
            except Exception:
                logger.exception("SSH: connection failed to %s:%d", config.host, config.port)
                raise

        # Try to open SFTP, but don't fail if it's not available (e.g., dropbear on OpenWrt)
        try:
            self._sftp = await asyncio.to_thread(self._client.open_sftp)
            logger.info("SSH: SFTP opened for %s:%d", config.host, config.port)
        except Exception as exc:
            logger.warning(
                "SSH: SFTP not available for %s:%d (%s); using SCP fallback",
                config.host,
                config.port,
                exc,
            )
            self._sftp = None

        get_interaction_logger().log_event(
            "ssh",
            self._interaction_cid(),
            "event",
            f"connected target={config.host}:{config.port} sftp={'on' if self._sftp else 'off'}",
        )

    async def disconnect(self) -> None:
        async with self._lock:
            if self._shell:
                try:
                    await asyncio.to_thread(self._shell.close)
                except Exception:
                    pass
                self._shell = None
            if self._sftp:
                try:
                    await asyncio.to_thread(self._sftp.close)
                except Exception:
                    pass
                self._sftp = None
            if self._client:
                try:
                    await asyncio.to_thread(self._client.close)
                except Exception:
                    pass
                self._client = None
            logger.info("SSH: disconnected")
            if self._interaction_cid():
                get_interaction_logger().log_event(
                    "ssh", self._interaction_cid(), "event", "disconnected"
                )

    async def execute(self, command: str, timeout: float) -> ExecuteResult:
        async with self._lock:
            self._assert_connected()
            started = time.monotonic()
            ilog = get_interaction_logger()
            cid = self._interaction_cid()
            ilog.log_event("ssh", cid, "cmd", command)

            def _exec():
                _stdin, stdout, _stderr = self._client.exec_command(
                    command, timeout=timeout
                )
                chan = stdout.channel
                out_chunks: list[bytes] = []
                err_chunks: list[bytes] = []

                # Drain stdout/stderr concurrently BEFORE asking for the exit
                # status.  paramiko's ``recv_exit_status()`` blocks without a
                # timeout, and its docs warn that it hangs indefinitely when
                # called before the channel window has been drained for large
                # output.  Doing it the other way round is a deadlock: the
                # status waits for the window, the window waits for a recv.
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if chan.recv_ready():
                        out_chunks.append(chan.recv(65536))
                    elif chan.recv_stderr_ready():
                        err_chunks.append(chan.recv_stderr(65536))
                    elif chan.exit_status_ready():
                        break
                    else:
                        time.sleep(0.01)

                if not chan.exit_status_ready():
                    # Deadline reached while the command is still running:
                    # recv_exit_status() would block forever here, so close
                    # the channel and report a timeout with partial output.
                    chan.close()
                    raise _CommandTimeout(b"".join(out_chunks), b"".join(err_chunks))

                # Final sweep: whatever the loop did not catch (e.g. a burst
                # that arrived right at the deadline) still gets collected.
                while chan.recv_ready():
                    out_chunks.append(chan.recv(65536))
                while chan.recv_stderr_ready():
                    err_chunks.append(chan.recv_stderr(65536))

                # Window is drained now, so this cannot hang.
                exit_code = chan.recv_exit_status()
                out = b"".join(out_chunks).decode("utf-8", errors="replace")
                err = b"".join(err_chunks).decode("utf-8", errors="replace")
                return out, err, exit_code

            try:
                out, err, exit_code = await asyncio.to_thread(_exec)
            except _CommandTimeout as exc:
                output = exc.out.decode("utf-8", errors="replace")
                err_text = exc.err.decode("utf-8", errors="replace")
                if err_text:
                    output += f"\n[stderr]\n{err_text}"
                return ExecuteResult(
                    output=output.strip("\r\n"),
                    exit_code=-1,
                    duration_ms=round((time.monotonic() - started) * 1000, 2),
                    timed_out=True,
                )
            except Exception as exc:  # noqa: BLE001 - must return a result unless transport died
                self._mark_lost_if_dead()
                return ExecuteResult(
                    output=str(exc),
                    exit_code=-1,
                    duration_ms=round((time.monotonic() - started) * 1000, 2),
                    timed_out=isinstance(exc, TimeoutError),
                )

            output = out
            if err:
                output += f"\n[stderr]\n{err}"
            res = ExecuteResult(
                output=output.strip("\r\n"),
                exit_code=exit_code,
                duration_ms=round((time.monotonic() - started) * 1000, 2),
            )
            ilog.log_event(
                "ssh", cid, "rx", f"(exit_code={exit_code})\n{res.output}"
            )
            return res

    @staticmethod
    def _drain_channel(chan: paramiko.Channel) -> bytes:
        chunks: list[bytes] = []
        while chan.recv_ready():
            chunks.append(chan.recv(65536))
        while getattr(chan, "recv_stderr_ready", lambda: False)():
            chunks.append(chan.recv_stderr(65536))
        return b"".join(chunks)

    @staticmethod
    def _read_channel_until_quiet(
        chan: paramiko.Channel, timeout_s: float, idle_s: float = 0.15
    ) -> bytes:
        deadline = time.monotonic() + timeout_s
        last_rx: float | None = None
        buf = bytearray()
        while time.monotonic() < deadline:
            got = False
            if chan.recv_ready():
                buf.extend(chan.recv(65536))
                got = True
            if getattr(chan, "recv_stderr_ready", lambda: False)():
                buf.extend(chan.recv_stderr(65536))
                got = True
            now = time.monotonic()
            if got:
                last_rx = now
                continue
            if last_rx is not None and (now - last_rx) >= idle_s:
                break
            if getattr(chan, "closed", False):
                break
            time.sleep(0.01)
        return bytes(buf)

    async def shell_open(
        self,
        term: str = "vt100",
        width: int = 160,
        height: int = 48,
        wait_s: float = 1.0,
    ) -> dict:
        """Open (or reuse) a persistent interactive PTY shell channel."""
        async with self._lock:
            self._assert_connected()
            if self.is_transport_dead():
                raise RuntimeError("SSH: connection lost")
            if self._shell is not None and not getattr(self._shell, "closed", False):
                return {"open": True, "already_open": True, "banner": ""}

            def _open() -> bytes:
                chan = self._client.invoke_shell(term=term, width=width, height=height)
                self._shell = chan
                return self._read_channel_until_quiet(chan, wait_s)

            banner_raw = await asyncio.to_thread(_open)
            banner = normalize_newlines(
                banner_raw.decode("utf-8", errors="replace")
            ).strip("\n")
            get_interaction_logger().log_event(
                "ssh", self._interaction_cid(), "event", "shell_opened"
            )
            if banner:
                get_interaction_logger().log_event(
                    "ssh", self._interaction_cid(), "shell_rx", banner
                )
            return {"open": True, "already_open": False, "banner": banner}

    async def shell_exec(
        self,
        command: str,
        prompt_pattern: str = "",
        timeout_s: float = 30.0,
    ) -> dict:
        """Run *command* in the persistent PTY shell, preserving CWD & env."""
        async with self._lock:
            self._assert_connected()
            chan = self._shell
            if chan is None or getattr(chan, "closed", False):
                self._shell = None
                raise RuntimeError("SSH shell is not open; call ssh_shell_open first")

            cmd_clean = command.rstrip("\r\n")
            ilog = get_interaction_logger()
            cid = self._interaction_cid()
            ilog.log_event("ssh", cid, "shell_tx", cmd_clean)

            if prompt_pattern:
                raw_pat = (
                    prompt_pattern[3:].strip().encode("utf-8")
                    if prompt_pattern.startswith("re:")
                    else re.escape(prompt_pattern.encode("utf-8"))
                )
                pattern = re.compile(raw_pat, re.MULTILINE)

                def _run_prompt() -> tuple[str, bool, str]:
                    self._drain_channel(chan)
                    chan.sendall((cmd_clean + "\n").encode("utf-8"))
                    deadline = time.monotonic() + timeout_s
                    buf = bytearray()
                    hit = None
                    while time.monotonic() < deadline:
                        if chan.recv_ready():
                            buf.extend(chan.recv(65536))
                            hit = pattern.search(bytes(buf))
                            if hit:
                                break
                        elif getattr(chan, "recv_stderr_ready", lambda: False)():
                            buf.extend(chan.recv_stderr(65536))
                        elif getattr(chan, "closed", False):
                            break
                        else:
                            time.sleep(0.01)
                    raw = bytes(buf[: hit.end()]) if hit else bytes(buf)
                    text = normalize_newlines(raw.decode("utf-8", errors="replace"))
                    matched_s = (
                        normalize_newlines(hit.group(0).decode("utf-8", errors="replace"))
                        if hit
                        else ""
                    )
                    return text, hit is None, matched_s

                output, timed_out, matched = await asyncio.to_thread(_run_prompt)
                lines = output.split("\n")
                if lines and lines[0].strip() == cmd_clean.strip():
                    output = "\n".join(lines[1:])
                return {
                    "output": output.strip("\n"),
                    "exit_code": None,
                    "timed_out": timed_out,
                    "matched_text": matched,
                }

            marker = f"__ICA_DONE_{uuid4().hex[:8]}__"
            sentinel_cmd = f'echo "{marker}:$?"'
            sentinel_re = re.compile(
                rf"(?:^|[\r\n]){re.escape(marker)}:(\d+)(?:\r?\n|$)".encode("utf-8")
            )

            def _run_sentinel() -> tuple[str, int | None, bool]:
                self._drain_channel(chan)
                payload = f"{cmd_clean}\n{sentinel_cmd}\n"
                chan.sendall(payload.encode("utf-8"))
                deadline = time.monotonic() + timeout_s
                buf = bytearray()
                hit = None
                while time.monotonic() < deadline:
                    if chan.recv_ready():
                        buf.extend(chan.recv(65536))
                        hit = sentinel_re.search(bytes(buf))
                        if hit:
                            break
                    elif getattr(chan, "recv_stderr_ready", lambda: False)():
                        buf.extend(chan.recv_stderr(65536))
                    elif getattr(chan, "closed", False):
                        break
                    else:
                        time.sleep(0.01)
                if hit:
                    raw = bytes(buf[: hit.start()])
                    code: int | None = int(hit.group(1))
                    timed_out_flag = False
                    # Drain immediate trailing prompt bytes quietly.
                    time.sleep(0.02)
                    self._drain_channel(chan)
                else:
                    raw = bytes(buf)
                    code = None
                    timed_out_flag = True
                return (
                    normalize_newlines(raw.decode("utf-8", errors="replace")),
                    code,
                    timed_out_flag,
                )

            output, exit_code, timed_out = await asyncio.to_thread(_run_sentinel)
            filtered: list[str] = []
            lines = output.split("\n")
            for idx, ln in enumerate(lines):
                stripped = ln.strip()
                if idx == 0 and stripped == cmd_clean.strip():
                    continue
                if marker in ln and "$?" in ln:
                    continue
                filtered.append(ln)
            clean_out = "\n".join(filtered).strip("\n")
            ilog.log_event(
                "ssh",
                cid,
                "shell_rx",
                f"(exit_code={exit_code}, timed_out={timed_out})\n{clean_out}",
            )
            return {
                "output": clean_out,
                "exit_code": exit_code,
                "timed_out": timed_out,
            }

    async def shell_send(self, data: str = "", read_timeout_s: float = 0.5) -> dict:
        """Send raw data/control chars (e.g. ``\\x03``) to persistent PTY shell."""
        async with self._lock:
            self._assert_connected()
            chan = self._shell
            if chan is None or getattr(chan, "closed", False):
                self._shell = None
                raise RuntimeError("SSH shell is not open; call ssh_shell_open first")

            payload = expand_escapes(data).encode("utf-8", errors="replace")
            ilog = get_interaction_logger()
            cid = self._interaction_cid()
            if payload:
                ilog.log_event(
                    "ssh",
                    cid,
                    "shell_tx",
                    repr(payload.decode("utf-8", errors="replace")),
                )

            def _send_and_read() -> bytes:
                if payload:
                    chan.sendall(payload)
                if read_timeout_s > 0:
                    return self._read_channel_until_quiet(chan, read_timeout_s)
                return b""

            out = await asyncio.to_thread(_send_and_read)
            text_out = normalize_newlines(out.decode("utf-8", errors="replace")).strip(
                "\n"
            )
            if text_out:
                ilog.log_event("ssh", cid, "shell_rx", text_out)
            return {
                "sent_bytes": len(payload),
                "output": text_out,
            }

    async def shell_close(self) -> None:
        """Close the persistent PTY shell channel if open."""
        async with self._lock:
            if self._shell is not None:
                try:
                    await asyncio.to_thread(self._shell.close)
                except Exception:
                    pass
                self._shell = None
                get_interaction_logger().log_event(
                    "ssh", self._interaction_cid(), "event", "shell_closed"
                )

    def _put_scp_sync(self, local: str, remote: str) -> None:
        transport = self._client.get_transport()
        if transport is None:
            raise RuntimeError("SSH transport is not available")
        with SCPClient(transport, socket_timeout=self._timeout) as scp:
            scp.put(local, remote_path=remote)

    def _get_scp_sync(self, remote: str, local: str) -> None:
        transport = self._client.get_transport()
        if transport is None:
            raise RuntimeError("SSH transport is not available")
        with SCPClient(transport, socket_timeout=self._timeout) as scp:
            scp.get(remote, local_path=local)

    async def upload(self, local: str, remote: str) -> TransferResult:
        async with self._lock:
            self._assert_connected()
            start = time.monotonic()

            used_scp = False
            if self._sftp is not None:
                def _put_sftp():
                    self._sftp.put(local, remote)

                try:
                    await asyncio.to_thread(_put_sftp)
                except FileNotFoundError as exc:
                    raise RuntimeError(f"SFTP upload failed: {exc}") from exc
                except Exception as exc:
                    logger.warning(
                        "SSH: SFTP upload failed (%s); falling back to SCP", exc
                    )
                    try:
                        await asyncio.to_thread(self._sftp.close)
                    except Exception:
                        pass
                    self._sftp = None
                    try:
                        await asyncio.to_thread(
                            lambda: self._put_scp_sync(local, remote)
                        )
                        used_scp = True
                    except Exception as scp_exc:
                        self._mark_lost_if_dead()
                        raise RuntimeError(f"SCP upload failed: {scp_exc}") from scp_exc
            if not used_scp and self._sftp is None:
                try:
                    await asyncio.to_thread(lambda: self._put_scp_sync(local, remote))
                except Exception as exc:
                    self._mark_lost_if_dead()
                    raise RuntimeError(f"SCP upload failed: {exc}") from exc

            duration = (time.monotonic() - start) * 1000
            size = os.path.getsize(local)
            return TransferResult(bytes_transferred=size, duration_ms=duration)

    async def download(self, remote: str, local: str) -> TransferResult:
        async with self._lock:
            self._assert_connected()
            start = time.monotonic()

            used_scp = False
            if self._sftp is not None:
                def _get_sftp():
                    self._sftp.get(remote, local)

                try:
                    await asyncio.to_thread(_get_sftp)
                except Exception as exc:
                    logger.warning(
                        "SSH: SFTP download failed (%s); falling back to SCP", exc
                    )
                    try:
                        await asyncio.to_thread(self._sftp.close)
                    except Exception:
                        pass
                    self._sftp = None
                    try:
                        await asyncio.to_thread(
                            lambda: self._get_scp_sync(remote, local)
                        )
                        used_scp = True
                    except Exception as scp_exc:
                        self._mark_lost_if_dead()
                        raise RuntimeError(
                            f"SCP download failed: {scp_exc}"
                        ) from scp_exc
            if not used_scp and self._sftp is None:
                try:
                    await asyncio.to_thread(lambda: self._get_scp_sync(remote, local))
                except Exception as exc:
                    self._mark_lost_if_dead()
                    raise RuntimeError(f"SCP download failed: {exc}") from exc

            duration = (time.monotonic() - start) * 1000
            size = os.path.getsize(local)
            return TransferResult(bytes_transferred=size, duration_ms=duration)

    def _assert_connected(self) -> None:
        if self._client is None:
            raise RuntimeError("SSH: not connected")

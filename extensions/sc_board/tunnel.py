"""SSH reverse tunnel — expose DUT ports on the build server's loopback.

PC 侧（跑本 MCP 的 Windows 主机）主动连 build server 的 sshd，请求
remote-forward，把 DUT 端口映射为服务器上的 ``127.0.0.1:<local_port>``。
例如 local_port=19400 → target 192.168.1.1:22：在服务器上
``ssh -p 19400 127.0.0.1`` 即等于 ``ssh 192.168.1.1``。

设计约束：
- 密码只存内存（``self._password``），MCP 进程重启即丢失；由流程预检
  带密码重新 ``start`` 闭环，不落盘、不进配置。
- watchdog 线程每 ``reconnect_interval_s`` 秒检查 transport，掉线自动
  重连并重新申请全部转发，``reconnect_count`` 计数供 status 观测。
- ``start`` 时若 local_port 已被占用（例如手动隧道还开着），
  ``request_port_forward`` 会失败，转成明确报错。
"""

from __future__ import annotations

import logging
import socket
import threading

import paramiko

logger = logging.getLogger(__name__)

_PUMP_BUF = 32768


class ReverseTunnel:
    """paramiko reverse tunnel: PC connects to server, maps DUT ports to
    the server's 127.0.0.1 via SSH remote port forwarding."""

    def __init__(self, cfg) -> None:
        self._cfg = cfg                 # AppConfig
        self._password = ""
        self._transport: paramiko.Transport | None = None
        self._stop_event = threading.Event()
        self._watchdog: threading.Thread | None = None
        self._reconnect_count = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    #  Forwarded-connection handling
    # ------------------------------------------------------------------ #

    def _handler(self, channel, origin, server) -> None:
        """forwarded-tcpip 回调：bridge to the DUT target, pump both ways.

        paramiko 以 3 个位置参数调用：``channel, (origin_addr, origin_port),
        (server_addr, server_port)``；``server[1]`` 是服务器监听端口（即
        请求转发的 local_port），据此查 target。

        注意：回调在 transport 的 run 线程里同步执行，必须尽快返回，
        桥接 I/O 交给独立的 pump 线程。
        """
        port = server[1]
        fwd = next(
            (f for f in self._cfg.tunnel_forwards
             if f["local_port"] == port),
            None,
        )
        if fwd is None:
            logger.error("tunnel: no forward configured for port %s", port)
            channel.close()
            return

        try:
            sock = socket.create_connection(
                (fwd["target_host"], fwd["target_port"]), timeout=5
            )
        except Exception:
            logger.exception(
                "tunnel: cannot reach target %s:%s",
                fwd["target_host"], fwd["target_port"],
            )
            channel.close()
            return

        threading.Thread(
            target=self._pump, args=(channel, sock), daemon=True
        ).start()

    @staticmethod
    def _pump(chan, sock: socket.socket) -> None:
        """Relay bytes between a paramiko channel and a plain socket."""
        def _copy(src, dst) -> None:
            try:
                while True:
                    data = src.recv(_PUMP_BUF)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:  # channel/socket death — not always OSError
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        reverse = threading.Thread(target=_copy, args=(sock, chan), daemon=True)
        reverse.start()
        try:
            _copy(chan, sock)
        finally:
            reverse.join(5)
            chan.close()
            sock.close()

    # ------------------------------------------------------------------ #
    #  Lifecycle
    # ------------------------------------------------------------------ #

    def start(self, password: str) -> None:
        """Open the transport, request all forwards, start the watchdog."""
        self._password = password
        self._stop_event.clear()
        with self._lock:
            self._connect_transport()
            try:
                self._request_forwards()
            except Exception:
                self._close_transport()
                raise
        self._watchdog = threading.Thread(
            target=self._watchdog_loop, name="tunnel-watchdog", daemon=True
        )
        self._watchdog.start()
        logger.info(
            "tunnel: up → %s",
            [f["local_port"] for f in self._cfg.tunnel_forwards],
        )

    def _load_private_key(self) -> paramiko.PKey | None:
        key_path = getattr(self._cfg, "server_key_path", "") or ""
        if not key_path:
            return None
        key_classes = [
            cls
            for cls in (
                getattr(paramiko, "Ed25519Key", None),
                getattr(paramiko, "RSAKey", None),
                getattr(paramiko, "ECDSAKey", None),
                getattr(paramiko, "DSSKey", None),
            )
            if cls is not None
        ]
        last_exc: Exception | None = None
        for cls in key_classes:
            try:
                return cls.from_private_key_file(
                    key_path, password=self._password or None
                )
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        raise RuntimeError(f"Failed to load SSH key {key_path!r}: {last_exc}")

    def _connect_transport(self) -> None:
        server_port = int(getattr(self._cfg, "server_port", 22) or 22)
        transport = paramiko.Transport((self._cfg.server_host, server_port))
        try:
            connect_kwargs: dict = {
                "username": self._cfg.server_user,
            }
            pkey = self._load_private_key()
            if pkey is not None and not self._password:
                connect_kwargs["pkey"] = pkey
            else:
                connect_kwargs["password"] = self._password
                if pkey is not None:
                    connect_kwargs["pkey"] = pkey
            transport.connect(**connect_kwargs)
        except Exception:
            transport.close()
            raise
        transport.set_keepalive(30)
        self._transport = transport

    def _request_forwards(self) -> None:
        """Request every configured forward; clear error on port conflict."""
        assert self._transport is not None
        requested: list[int] = []
        for f in self._cfg.tunnel_forwards:
            port = f["local_port"]
            try:
                self._transport.request_port_forward(
                    "127.0.0.1", port, self._handler
                )
            except Exception as exc:
                # roll back the forwards that did succeed on this transport
                for done in requested:
                    try:
                        self._transport.cancel_port_forward("127.0.0.1", done)
                    except Exception:
                        pass
                raise RuntimeError(
                    f"port {port} in use — 手动隧道还开着？({exc})"
                ) from exc
            requested.append(port)

    def _watchdog_loop(self) -> None:
        while not self._stop_event.wait(self._cfg.reconnect_interval_s):
            with self._lock:
                # stop() may have been called while we were waiting for the
                # lock; a reconnect started after a stop would leak the ports.
                if self._stop_event.is_set():
                    return
                if self._transport is not None and self._transport.is_active():
                    continue
                logger.warning("tunnel down, reconnecting…")
                try:
                    self._close_transport()
                    self._connect_transport()
                    self._request_forwards()
                    self._reconnect_count += 1
                    logger.info("tunnel: reconnected (#%d)", self._reconnect_count)
                except Exception:
                    logger.exception("tunnel reconnect failed")

    def _close_transport(self) -> None:
        transport, self._transport = self._transport, None
        if transport is None:
            return
        for f in self._cfg.tunnel_forwards:
            try:
                transport.cancel_port_forward("127.0.0.1", f["local_port"])
            except Exception:
                pass
        transport.close()

    def stop(self) -> None:
        """Cancel forwards, close the transport, stop the watchdog."""
        self._stop_event.set()
        watchdog = self._watchdog
        if watchdog is not None:
            watchdog.join(5)
        with self._lock:
            self._close_transport()
        self._password = ""
        logger.info("tunnel: stopped")

    def status(self) -> dict:
        with self._lock:
            active = bool(self._transport and self._transport.is_active())
            return {
                "transport_active": active,
                "forwards": [f["local_port"] for f in self._cfg.tunnel_forwards],
                "reconnect_count": self._reconnect_count,
            }

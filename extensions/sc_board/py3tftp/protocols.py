# Adapted from sirMackk/py3tftp (MIT License, Copyright (c) 2016 sirMackk)
"""Asyncio TFTP server/transfer DatagramProtocol handlers."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from . import file_io, tftp_parsing
from .exceptions import ProtocolException
from .tftp_packet import TFTPPacketFactory

logger = logging.getLogger(__name__)


class BaseTFTPProtocol(asyncio.DatagramProtocol):
    supported_opts = {
        b"blksize": tftp_parsing.blksize_parser,
        b"timeout": tftp_parsing.timeout_parser,
        b"tsize": tftp_parsing.tsize_parser,
        b"windowsize": tftp_parsing.windowsize_parser,
    }

    default_opts = {
        b"timeout": 0.5,
        b"conn_timeout": 5.0,
        b"blksize": 512,
        b"windowsize": 1,
    }

    def __init__(
        self,
        packet: bytes,
        file_handler_cls,
        remote_addr: tuple[str, int],
        extra_opts: dict | None = None,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        on_close=None,
    ) -> None:
        self.packet_factory = TFTPPacketFactory(
            supported_opts=self.supported_opts,
            default_opts=self.default_opts,
        )
        self.remote_addr = remote_addr
        self.packet = self.packet_factory.from_bytes(packet)
        self.extra_opts = extra_opts or {}
        self.file_handler_cls = file_handler_cls
        self.loop = loop or asyncio.get_running_loop()
        self._on_close = on_close
        self.transport = None
        self.retransmit = None
        self.h_timeout = None
        self.file_handler = None
        self.finished = False
        self.retransmits: list = []

    def _close_file_handler(self) -> None:
        if self.file_handler is not None:
            close_fn = getattr(self.file_handler, "close", None)
            if callable(close_fn):
                close_fn()

    def datagram_received(self, data: bytes, addr) -> None:
        raise NotImplementedError

    def initialize_transfer(self) -> None:
        raise NotImplementedError

    def next_datagram(self):
        raise NotImplementedError

    def connection_made(self, transport) -> None:
        self.transport = transport
        self.handle_initialization()

    def handle_initialization(self) -> None:
        logger.debug("Initializing TFTP transfer to %s", self.remote_addr)
        try:
            self.set_proto_attributes()
            self.initialize_transfer()

            if self.r_opts:
                self.counter = 0
                pkt = self.packet_factory.create_packet("OCK", r_opts=self.r_opts)
            else:
                pkt = self.next_datagram()
        except FileExistsError:
            logger.error('"%s" already exists', self.filename)
            pkt = self.packet_factory.err_file_exists()
        except PermissionError:
            logger.error('Access denied for "%s"', self.filename)
            pkt = self.packet_factory.err_access_violation()
        except FileNotFoundError:
            logger.error('File "%s" not found', self.filename)
            pkt = self.packet_factory.err_file_not_found()

        self.send_opening_packet(pkt.to_bytes())
        if pkt.is_err():
            self.handle_err_pkt()

    def set_proto_attributes(self) -> None:
        self.filename = self.packet.fname
        self.r_opts = self.packet.r_opts
        self.opts = {**self.default_opts, **self.extra_opts, **self.r_opts}

    def connection_lost(self, exc) -> None:
        self.conn_reset()
        self._close_file_handler()
        if callable(self._on_close):
            self._on_close(self)
        if exc:
            logger.error("TFTP connection lost (%s): %s", self.remote_addr, exc)
        else:
            logger.info("TFTP connection to %s:%s terminated", *self.remote_addr)

    def error_received(self, exc) -> None:
        self.conn_reset()
        self._close_file_handler()
        if self.transport is not None:
            self.transport.close()
        logger.error("TFTP error from %s (%s): %s", self.remote_addr, self.filename, exc)

    def send_opening_packet(self, packet: bytes) -> None:
        self.reply_to_client(packet)
        self.h_timeout = self.loop.call_later(self.opts[b"conn_timeout"], self.conn_timeout)

    def reply_to_client(self, packet: bytes) -> None:
        self.transport.sendto(packet, self.remote_addr)
        self.retransmit = self.loop.call_later(
            self.opts[b"timeout"], self.reply_to_client, packet
        )
        if self.opts[b"windowsize"] > 1:
            self.retransmits.append(self.retransmit)

    def handle_err_pkt(self) -> None:
        self.conn_reset()
        self._close_file_handler()
        if self.transport is not None:
            self.loop.call_soon(self.transport.close)

    def retransmit_reset(self) -> None:
        if self.opts[b"windowsize"] > 1:
            for item in self.retransmits:
                item.cancel()
            self.retransmits = []
        elif self.retransmit:
            self.retransmit.cancel()
            self.retransmit = None

    def conn_reset(self) -> None:
        self.retransmit_reset()
        if self.h_timeout:
            self.h_timeout.cancel()
            self.h_timeout = None

    def conn_timeout(self) -> None:
        logger.error("TFTP transfer to %s timed out (%s)", self.remote_addr, self.filename)
        self.retransmit_reset()
        self._close_file_handler()
        if self.transport is not None:
            self.transport.close()

    def conn_timeout_reset(self) -> None:
        self.conn_reset()
        self.h_timeout = self.loop.call_later(self.opts[b"conn_timeout"], self.conn_timeout)

    def is_correct_tid(self, addr) -> bool:
        if self.remote_addr[1] == addr[1]:
            return True
        err_response = self.packet_factory.err_unknown_tid()
        self.transport.sendto(err_response.to_bytes(), addr)
        return False


class WRQProtocol(BaseTFTPProtocol):
    def __init__(self, wrq, file_handler_cls, addr, opts, **kwargs) -> None:
        super().__init__(wrq, file_handler_cls, addr, opts, **kwargs)
        logger.info("TFTP WRQ from %s", self.remote_addr)

    def next_datagram(self):
        return self.packet_factory.create_packet(pkt_type="ACK", block_no=self.counter)

    def initialize_transfer(self) -> None:
        self.counter = 0
        self.file_handler = self.file_handler_cls(self.filename, self.opts[b"blksize"])

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            packet = self.packet_factory.from_bytes(data)
        except Exception:
            return

        if self.is_correct_tid(addr) and packet.is_err():
            self.handle_err_pkt()
            return
        if (
            self.is_correct_tid(addr)
            and packet.is_data()
            and packet.is_correct_sequence((self.counter + 1) % 65536)
        ):
            self.conn_timeout_reset()
            self.counter = (self.counter + 1) % 65536
            reply_packet = self.next_datagram()
            self.reply_to_client(reply_packet.to_bytes())

            self.file_handler.write_chunk(packet.data)
            if len(packet.data) < self.opts[b"blksize"]:
                logger.info('TFTP WRQ "%s" from %s completed', self.filename, self.remote_addr)
                self.retransmit_reset()
                self._close_file_handler()
                if self.transport is not None:
                    self.transport.close()


class RRQProtocol(BaseTFTPProtocol):
    def __init__(self, rrq, file_handler_cls, addr, opts, **kwargs) -> None:
        super().__init__(rrq, file_handler_cls, addr, opts, **kwargs)
        logger.info("TFTP RRQ from %s", self.remote_addr)

    def next_datagram(self):
        return self.packet_factory.create_packet(
            pkt_type="DAT",
            block_no=self.counter,
            data=self.file_handler.read_chunk(),
        )

    def initialize_transfer(self) -> None:
        self.counter = 1
        self.file_handler = self.file_handler_cls(self.filename, self.opts[b"blksize"])
        if b"tsize" in self.r_opts:
            self.r_opts[b"tsize"] = self.file_handler.file_size()
        if self.opts[b"windowsize"] > 1:
            self.packets = [None] * self.opts[b"windowsize"]

    def datagram_received_default(self, data: bytes, addr) -> None:
        try:
            packet = self.packet_factory.from_bytes(data)
        except Exception:
            return
        if self.is_correct_tid(addr) and packet.is_err():
            self.handle_err_pkt()
            return
        if (
            self.is_correct_tid(addr)
            and packet.is_ack()
            and packet.is_correct_sequence(self.counter)
        ):
            self.conn_timeout_reset()
            if self.file_handler.finished:
                self._close_file_handler()
                self.transport.close()
                return
            self.counter = (self.counter + 1) % 65536
            pkt = self.next_datagram()
            self.reply_to_client(pkt.to_bytes())

    def is_packet_inside_window(self, packet, windowsize: int) -> bool:
        return (self.counter - windowsize) < packet.block_no <= self.counter

    def datagram_received_windowsize(self, data: bytes, addr, windowsize: int) -> None:
        try:
            packet = self.packet_factory.from_bytes(data)
        except Exception:
            return
        if self.is_correct_tid(addr) and packet.is_err():
            self.handle_err_pkt()
            return
        if (
            self.is_correct_tid(addr)
            and packet.is_ack()
            and self.is_packet_inside_window(packet, windowsize)
        ):
            self.conn_timeout_reset()
            if packet.is_correct_sequence(self.counter):
                if self.file_handler.finished:
                    self._close_file_handler()
                    self.transport.close()
                    return
                newpknum = windowsize
            else:
                cntdif = self.counter - packet.block_no
                newpknum = windowsize - cntdif
                self.counter += 1 - newpknum
            for i in range(newpknum):
                if self.file_handler.finished:
                    self.packets = self.packets[-i:]
                    break
                self.packets.pop(0)
                self.counter = (self.counter + 1) % 65536
                pkt = self.next_datagram()
                self.packets.append(pkt)
            for pkt in self.packets:
                self.reply_to_client(pkt.to_bytes())

    def datagram_received(self, data: bytes, addr) -> None:
        if self.opts[b"windowsize"] > 1:
            self.datagram_received_windowsize(data, addr, self.opts[b"windowsize"])
        else:
            self.datagram_received_default(data, addr)


class BaseTFTPServerProtocol(asyncio.DatagramProtocol):
    def __init__(
        self,
        host_interface: str,
        loop: asyncio.AbstractEventLoop,
        extra_opts: dict | None = None,
        *,
        root_dir: str | Path | None = None,
    ) -> None:
        self.host_interface = host_interface
        self.loop = loop
        self.extra_opts = extra_opts or {}
        self.root_dir = Path(root_dir).resolve() if root_dir else Path.cwd().resolve()
        self.packet_factory = TFTPPacketFactory()
        self.transport = None
        self.active_transfers: set[BaseTFTPProtocol] = set()

    def select_protocol(self, request):
        raise NotImplementedError

    def select_file_handler(self, first_packet):
        raise NotImplementedError

    def connection_made(self, transport) -> None:
        logger.info("Builtin TFTP listening (root=%s)", self.root_dir)
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            first_packet = self.packet_factory.from_bytes(data)
            protocol_cls = self.select_protocol(first_packet)
            file_handler_cls = self.select_file_handler(first_packet)
        except Exception as exc:
            logger.debug("Ignoring invalid TFTP request from %s: %s", addr, exc)
            return

        def _on_close(proto: BaseTFTPProtocol) -> None:
            self.active_transfers.discard(proto)

        def _factory():
            proto = protocol_cls(
                data,
                file_handler_cls,
                addr,
                self.extra_opts,
                loop=self.loop,
                on_close=_on_close,
            )
            self.active_transfers.add(proto)
            return proto

        connect = self.loop.create_datagram_endpoint(
            _factory, local_addr=(self.host_interface, 0)
        )
        self.loop.create_task(connect)

    def close_active_transfers(self) -> None:
        for proto in list(self.active_transfers):
            proto.conn_reset()
            proto._close_file_handler()
            if proto.transport is not None:
                proto.transport.close()
        self.active_transfers.clear()

    def connection_lost(self, exc) -> None:
        self.close_active_transfers()
        logger.info("Builtin TFTP server stopped")


class TFTPServerProtocol(BaseTFTPServerProtocol):
    def select_protocol(self, packet):
        if packet.is_rrq():
            return RRQProtocol
        if packet.is_wrq():
            return WRQProtocol
        raise ProtocolException("Received incompatible request, ignoring.")

    def select_file_handler(self, packet):
        root = self.root_dir
        if packet.is_wrq():
            return lambda filename, blksize: file_io.FileWriter(
                filename, blksize, packet.mode, root_dir=root
            )
        return lambda filename, blksize: file_io.FileReader(
            filename, blksize, packet.mode, root_dir=root
        )

# Adapted from sirMackk/py3tftp (MIT License, Copyright (c) 2016 sirMackk)
"""TFTP packet parsing & serialization (RFC 1350 + OACK)."""

from __future__ import annotations

from . import tftp_parsing
from .exceptions import BadPacketType


class TFTPPacketFactory:
    """Parse wire bytes into typed TFTP packets and construct responses."""

    def __init__(self, supported_opts=None, default_opts=None) -> None:
        self.supported_opts = supported_opts or {}
        self.default_opts = default_opts or {}

    @classmethod
    def create_packet(cls, pkt_type=None, **kwargs):
        if pkt_type in ("RRQ", "WRQ"):
            return TFTPRequestPacket(pkt_type, **kwargs)
        if pkt_type == "DAT":
            return TFTPDatPacket(**kwargs)
        if pkt_type == "ACK":
            return TFTPAckPacket(**kwargs)
        if pkt_type == "OCK":
            return TFTPOckPacket(**kwargs)
        if pkt_type == "ERR":
            return TFTPErrPacket(**kwargs)
        raise BadPacketType(f'Unknown packet type - "{pkt_type}"')

    def from_bytes(self, data: bytes):
        try:
            pkt_type = BaseTFTPPacket.pkt_types[data[:2]].upper()
        except KeyError as exc:
            raise BadPacketType(
                "Cannot create packet from raw bytes, unknown packet type."
            ) from exc

        if pkt_type in ("RRQ", "WRQ"):
            fname, mode, r_opts = tftp_parsing.validate_req(
                *tftp_parsing.parse_req(data[2:]),
                supported_opts=self.supported_opts,
                default_opts=self.default_opts,
            )
            return self.create_packet(
                pkt_type=pkt_type,
                fname=fname,
                mode=mode,
                r_opts=r_opts,
            )
        if pkt_type == "DAT":
            block_no = BaseTFTPPacket.unpack_short(data[2:4])
            return self.create_packet(
                pkt_type=pkt_type,
                block_no=block_no,
                data=data[4:],
            )
        if pkt_type == "ACK":
            block_no = BaseTFTPPacket.unpack_short(data[2:4])
            return self.create_packet(pkt_type=pkt_type, block_no=block_no)
        if pkt_type == "OCK":
            _, _, r_opts = tftp_parsing.validate_req(
                *tftp_parsing.parse_req(data[2:]),
                supported_opts=self.supported_opts,
                default_opts=self.default_opts,
            )
            return self.create_packet(pkt_type=pkt_type, r_opts=r_opts)
        if pkt_type == "ERR":
            code = BaseTFTPPacket.unpack_short(data[2:4])
            msg = data[4:]
            return self.create_packet(pkt_type, code=code, msg=msg)
        raise BadPacketType(f"Unsupported packet type: {pkt_type}")

    @classmethod
    def err_file_exists(cls):
        return cls.create_packet("ERR", code=6, msg="File already exists")

    @classmethod
    def err_access_violation(cls):
        return cls.create_packet("ERR", code=2, msg="Access violation")

    @classmethod
    def err_file_not_found(cls):
        return cls.create_packet("ERR", code=1, msg="File not found")

    @classmethod
    def err_unknown_tid(cls):
        return cls.create_packet("ERR", code=5, msg="Unknown transfer id")


class BaseTFTPPacket:
    pkt_types = {
        b"\x00\x01": "RRQ",
        b"\x00\x02": "WRQ",
        b"\x00\x03": "DAT",
        b"\x00\x04": "ACK",
        b"\x00\x05": "ERR",
        b"\x00\x06": "OCK",
        "RRQ": b"\x00\x01",
        "WRQ": b"\x00\x02",
        "DAT": b"\x00\x03",
        "ACK": b"\x00\x04",
        "ERR": b"\x00\x05",
        "OCK": b"\x00\x06",
    }

    def __init__(self) -> None:
        self.pkt_type: str | None = None
        self.block_no: int = 0

    def to_bytes(self) -> bytes:
        raise NotImplementedError

    def is_ack(self) -> bool:
        return self.pkt_type == "ACK"

    def is_correct_sequence(self, expected_block_no: int) -> bool:
        return expected_block_no == self.block_no

    def is_data(self) -> bool:
        return self.pkt_type == "DAT"

    def is_err(self) -> bool:
        return self.pkt_type == "ERR"

    def is_rrq(self) -> bool:
        return self.pkt_type == "RRQ"

    def is_wrq(self) -> bool:
        return self.pkt_type == "WRQ"

    def is_ock(self) -> bool:
        return self.pkt_type == "OCK"

    @property
    def size(self) -> int:
        return len(self.to_bytes())

    @classmethod
    def _to_bytes(cls, item) -> bytes:
        if isinstance(item, bytes):
            return item
        return str(item).encode("ascii")

    @classmethod
    def serialize_options(cls, options: dict) -> bytes:
        opt_items = [val for pair in options.items() for val in pair]
        opt_items = [cls._to_bytes(val) for val in opt_items]
        return b"\x00".join(opt_items)

    @classmethod
    def pack_short(cls, number: int) -> bytes:
        return number.to_bytes(2, byteorder="big")

    @classmethod
    def unpack_short(cls, data: bytes) -> int:
        return int.from_bytes(data, byteorder="big")


def text_to_bytes(string) -> bytes:
    if not isinstance(string, bytes):
        return bytes(string, encoding="utf-8")
    return string


class TFTPRequestPacket(BaseTFTPPacket):
    def __init__(self, pkt_type, **kwargs) -> None:
        super().__init__()
        self.pkt_type = pkt_type.upper()
        self.fname = text_to_bytes(kwargs["fname"])
        self.mode = text_to_bytes(kwargs["mode"])
        self.r_opts = kwargs.get("r_opts", {})

    def to_bytes(self) -> bytes:
        packet = [
            self.pkt_types[self.pkt_type] + self.fname,
            self.mode,
            BaseTFTPPacket.serialize_options(self.r_opts),
        ]
        return b"\x00".join([part for part in packet if part]) + b"\x00"


class TFTPAckPacket(BaseTFTPPacket):
    def __init__(self, **kwargs) -> None:
        super().__init__()
        self.pkt_type = "ACK"
        self.block_no = kwargs["block_no"]

    def to_bytes(self) -> bytes:
        return b"".join([self.pkt_types["ACK"], BaseTFTPPacket.pack_short(self.block_no)])


class TFTPDatPacket(BaseTFTPPacket):
    def __init__(self, **kwargs) -> None:
        super().__init__()
        self.pkt_type = "DAT"
        self.block_no = kwargs["block_no"]
        self.data = kwargs["data"]

    def to_bytes(self) -> bytes:
        return b"".join(
            [
                self.pkt_types["DAT"],
                BaseTFTPPacket.pack_short(self.block_no),
                self.data,
            ]
        )


class TFTPOckPacket(BaseTFTPPacket):
    def __init__(self, **kwargs) -> None:
        super().__init__()
        self.pkt_type = "OCK"
        self.options = kwargs.get("r_opts", {})

    def to_bytes(self) -> bytes:
        return b"".join(
            [
                self.pkt_types["OCK"],
                BaseTFTPPacket.serialize_options(self.options),
                b"\x00",
            ]
        )


class TFTPErrPacket(BaseTFTPPacket):
    def __init__(self, **kwargs) -> None:
        super().__init__()
        self.pkt_type = "ERR"
        self.code = kwargs["code"]
        self.msg = kwargs["msg"]

    def to_bytes(self) -> bytes:
        msg_bytes = (
            self.msg if isinstance(self.msg, bytes) else self.msg.encode("ascii", errors="replace")
        )
        return b"".join(
            [
                self.pkt_types["ERR"],
                BaseTFTPPacket.pack_short(self.code),
                msg_bytes,
                b"\x00",
            ]
        )

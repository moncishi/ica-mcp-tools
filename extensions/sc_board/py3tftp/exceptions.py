# Adapted from sirMackk/py3tftp (MIT License, Copyright (c) 2016 sirMackk)
"""Exceptions raised by the builtin py3tftp server."""

from __future__ import annotations


class Py3tftpError(Exception):
    pass


class ProtocolException(Py3tftpError):
    pass


class UnacknowledgedOption(Py3tftpError):
    pass


class BadRequest(Py3tftpError):
    pass


class BadPacketType(Py3tftpError):
    pass

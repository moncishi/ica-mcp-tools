# Adapted from sirMackk/py3tftp (MIT License, Copyright (c) 2016 sirMackk)
"""TFTP request/option parsers (RFC 1350, 2347, 2348, 2349, 7440)."""

from __future__ import annotations

import logging

from .exceptions import BadRequest, UnacknowledgedOption

logger = logging.getLogger(__name__)


def validate_req(fname, mode, opts, supported_opts=None, default_opts=None):
    """Validate an RRQ or WRQ filename, mode, and optional RFC 2347 extensions."""
    supported_opts = supported_opts or {}
    acknowledged_options = {}

    for option, value in opts.items():
        opt_low = option.lower()
        if opt_low in supported_opts:
            try:
                acknowledged_options[opt_low] = supported_opts[opt_low](value)
            except UnacknowledgedOption as exc:
                logger.debug("%s", exc)
            except ValueError:
                logger.debug('Ignoring malformed TFTP option "%r": "%r"', option, value)

    return fname.decode("utf-8", errors="strict"), mode, acknowledged_options


def parse_req(req: bytes):
    """Split NUL-delimited RRQ/WRQ payload into ``(fname, mode, opts_dict)``."""
    try:
        fname, mode, *opts = [item for item in req.split(b"\x00") if item]
    except ValueError as exc:
        raise BadRequest(f"Could not parse request: {req!r}") from exc
    options = dict(zip(opts[::2], opts[1::2]))
    return fname, mode, options


def blksize_parser(val: bytes, lower_bound: int = 8, upper_bound: int = 65464) -> int:
    """Parse and clamp RFC 2348 ``blksize``."""
    value = int(val)
    if value > upper_bound:
        return upper_bound
    if value < lower_bound:
        raise UnacknowledgedOption(
            f'Requested blksize "{value}" below RFC limit ({lower_bound})'
        )
    return value


def timeout_parser(
    val: bytes, lower_bound: int = 1, upper_bound: int = 255
) -> float:
    """Parse RFC 2349 ``timeout``."""
    value = float(val)
    if value > upper_bound or value < lower_bound:
        raise UnacknowledgedOption(
            f'Requested timeout "{value}" outside RFC range ({lower_bound}-{upper_bound})'
        )
    return value


def tsize_parser(val: bytes, lower_bound: int = 0, upper_bound=None) -> int:
    """Parse RFC 2349 ``tsize``."""
    return int(val)


def windowsize_parser(
    val: bytes, lower_bound: int = 1, upper_bound: int = 65535
) -> int:
    """Parse and clamp RFC 7440 ``windowsize``."""
    value = int(val)
    if value > upper_bound:
        return upper_bound
    if value < lower_bound:
        raise UnacknowledgedOption(
            f'Requested windowsize "{value}" below RFC limit ({lower_bound})'
        )
    return value

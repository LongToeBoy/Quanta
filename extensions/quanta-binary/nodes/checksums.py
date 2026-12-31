"""Checksums and CRCs over bytes. CRC-32 and Adler-32 come from zlib; the CRC-8 and CRC-16
variants are table-driven implementations of the standard (Rocksoft model) parameters below."""
from __future__ import annotations

import zlib

from quanta.sdk import Input, Node, Output, Parameter

from .common import as_bytes

# name: (width, poly, init, reflect in/out, xorout)
CRC_MODELS = {
    "crc8": (8, 0x07, 0x00, False, 0x00),              # CRC-8/SMBUS
    "crc8-maxim": (8, 0x31, 0x00, True, 0x00),         # Dallas/Maxim 1-Wire
    "crc16-ccitt-false": (16, 0x1021, 0xFFFF, False, 0x0000),
    "crc16-xmodem": (16, 0x1021, 0x0000, False, 0x0000),
    "crc16-kermit": (16, 0x1021, 0x0000, True, 0x0000),
    "crc16-modbus": (16, 0x8005, 0xFFFF, True, 0x0000),
    "crc16-arc": (16, 0x8005, 0x0000, True, 0x0000),
}
ALGORITHMS = ["crc32", "adler32", *CRC_MODELS, "sum8", "xor8"]
_tables: dict[str, list[int]] = {}


def _reflect(v: int, width: int) -> int:
    r = 0
    for _ in range(width):
        r = (r << 1) | (v & 1)
        v >>= 1
    return r


def _table(name: str) -> list[int]:
    t = _tables.get(name)
    if t is None:
        width, poly, _, refl, _ = CRC_MODELS[name]
        top, mask = 1 << (width - 1), (1 << width) - 1
        t = []
        for b in range(256):
            if refl:
                c, rp = b, _reflect(poly, width)
                for _ in range(8):
                    c = (c >> 1) ^ rp if c & 1 else c >> 1
            else:
                c = b << (width - 8)
                for _ in range(8):
                    c = ((c << 1) ^ poly) & mask if c & top else (c << 1) & mask
            t.append(c)
        _tables[name] = t
    return t


def crc(name: str, data: bytes) -> int:
    if name == "crc32":
        return zlib.crc32(data)
    if name == "adler32":
        return zlib.adler32(data)
    if name == "sum8":
        return sum(data) & 0xFF
    if name == "xor8":
        x = 0
        for b in data:
            x ^= b
        return x
    width, _, init, refl, xorout = CRC_MODELS[name]
    t, c, mask = _table(name), init, (1 << width) - 1
    if refl:
        for b in data:
            c = (c >> 8) ^ t[(c ^ b) & 0xFF]
    else:
        for b in data:
            c = ((c << 8) & mask) ^ t[((c >> (width - 8)) ^ b) & 0xFF]
    return (c ^ xorout) & mask


WIDTHS = {"crc32": 4, "adler32": 4, "sum8": 1, "xor8": 1, **{k: v[0] // 8 for k, v in CRC_MODELS.items()}}


class Checksum(Node):
    """CRC or checksum of bytes. ``value`` is the integer; ``data`` is it as bytes in the chosen
    byte order, ready to append to a frame (Modbus RTU appends its CRC little-endian).
    sum8 is the byte sum mod 256 and xor8 the XOR of all bytes (LRC-style)."""
    identifier = "quanta.binary.checksum"
    display_name = "CRC / Checksum"
    category = "Binary/Checksums"
    inputs = {"data": Input("core.bytes")}
    outputs = {"value": Output("core.int"), "data": Output("core.bytes")}
    parameters = {"algorithm": Parameter("choice", default="crc32", choices=ALGORITHMS),
                  "byteorder": Parameter("choice", default="big", choices=["big", "little"])}
    run_in_thread = False

    def process(self, inputs, ctx):
        algo = self.parameters["algorithm"]
        v = crc(algo, as_bytes(inputs["data"]))
        return {"value": v, "data": v.to_bytes(WIDTHS[algo], self.parameters["byteorder"])}


CHECKSUM_NODES = [Checksum]

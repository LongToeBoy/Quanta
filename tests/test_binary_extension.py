"""quanta.binary: bytes, struct packing, bit operations and checksums (known test vectors)."""
from __future__ import annotations

import zlib

import pytest

from quanta.sdk import NodeError

from nodekit import call

B = "quanta.binary."
CHECK = b"123456789"


def test_constant_and_codecs(app):
    assert call(app, B + "constant", value="de ad BE ef") == {"data": b"\xde\xad\xbe\xef"}
    assert call(app, B + "constant", value="hi", format="text") == {"data": b"hi"}
    assert call(app, B + "constant", value="aGk=", format="base64") == {"data": b"hi"}
    with pytest.raises(Exception):
        call(app, B + "constant", value="zz")
    assert call(app, B + "hex_encode", {"data": b"\x01\xab"}, separator=" ", uppercase=True) == {"text": "01 AB"}
    assert call(app, B + "hex_decode", {"text": "01:ab"}) == {"data": b"\x01\xab"}
    with pytest.raises(NodeError):
        call(app, B + "hex_decode", {"text": "abc"})
    assert call(app, B + "base64_encode", {"data": b"\xfb\xff"}, url_safe=True, padding=False) == {"text": "-_8"}
    assert call(app, B + "base64_decode", {"text": "-_8"}, url_safe=True) == {"data": b"\xfb\xff"}
    with pytest.raises(NodeError):
        call(app, B + "base64_decode", {"text": "a$b"})


def test_bytes_ops(app):
    assert call(app, B + "concat", {"a": b"ab", "b": b"c"}) == {"data": b"abc"}
    assert call(app, B + "slice", {"data": b"abcdef"}, start=1, stop=-1) == {"data": b"bcde"}
    assert call(app, B + "split", {"data": b"a\nb\n"}) == {"parts": [b"a", b"b", b""]}
    assert call(app, B + "split", {"data": b"a\nb\n"}, keep_empty=False) == {"parts": [b"a", b"b"]}
    assert call(app, B + "split", {"data": b"abcde"}, mode="chunks", size=2) == {"parts": [b"ab", b"cd", b"e"]}
    with pytest.raises(NodeError):
        call(app, B + "concat", {"a": b"x", "b": "y"})


def test_pack_unpack(app):
    data = call(app, B + "pack", {"a": 1, "b": -2})["data"]
    assert data == b"\x01\x00\xfe\xff"
    assert call(app, B + "unpack", {"data": data}) == {"values": [1, -2], "a": 1, "b": -2}
    with pytest.raises(NodeError):
        call(app, B + "unpack", {"data": data + b"\x00"})
    assert call(app, B + "unpack", {"data": data + b"\x00"}, trailing="ignore")["values"] == [1, -2]
    with pytest.raises(NodeError):
        call(app, B + "unpack", {"data": b"\x01"})
    rep = call(app, B + "unpack", {"data": b"\x01\x00\x02\x00\x03\x00\x04\x00"}, repeat=True)
    assert rep["values"] == [[1, 2], [3, 4]]
    with pytest.raises(NodeError):
        call(app, B + "pack", {"a": 70000, "b": 0})
    with pytest.raises(Exception):
        call(app, B + "pack", {"a": 1, "b": 2}, format="hh")  # byte order is required
    assert call(app, B + "int_to_bytes", {"value": 258}, length=2) == {"data": b"\x01\x02"}
    assert call(app, B + "int_to_bytes", {"value": -1}, length=1, signed=True) == {"data": b"\xff"}
    with pytest.raises(NodeError):
        call(app, B + "int_to_bytes", {"value": 256}, length=1)
    assert call(app, B + "bytes_to_int", {"data": b"\x01\x02"}, byteorder="little") == {"value": 513}
    assert call(app, B + "bytes_to_int", {"data": b"\xff\xfe"}, signed=True) == {"value": -2}
    assert call(app, B + "byteswap", {"data": b"\x01\x02\x03\x04"}) == {"data": b"\x02\x01\x04\x03"}
    with pytest.raises(NodeError):
        call(app, B + "byteswap", {"data": b"\x01\x02\x03"})


def test_bits(app):
    assert call(app, B + "and", {"a": 0b1100, "b": 0b1010}) == {"result": 0b1000}
    assert call(app, B + "or", {"a": 0b1100, "b": 0b1010}) == {"result": 0b1110}
    assert call(app, B + "xor", {"a": 0xFF, "b": 0x0F}) == {"result": 0xF0}
    assert call(app, B + "not", {"value": 0x0F}) == {"result": 0xF0}
    assert call(app, B + "not", {"value": 0}, width=16) == {"result": 0xFFFF}
    assert call(app, B + "shift_left", {"value": 0x81}, bits=1, width=8) == {"result": 0x02}
    assert call(app, B + "shift_right", {"value": 0x80}, bits=7) == {"result": 1}
    assert call(app, B + "extract_bits", {"value": 0b101100}, offset=2, count=3) == {"result": 0b011, "flag": True}
    with pytest.raises(NodeError):
        call(app, B + "and", {"a": 1.0, "b": 1})
    with pytest.raises(NodeError):
        call(app, B + "not", {"value": -1})


@pytest.mark.parametrize("algorithm,expected", [
    ("crc32", zlib.crc32(CHECK)), ("adler32", zlib.adler32(CHECK)),
    ("crc8", 0xF4), ("crc8-maxim", 0xA1),
    ("crc16-ccitt-false", 0x29B1), ("crc16-xmodem", 0x31C3), ("crc16-kermit", 0x2189),
    ("crc16-modbus", 0x4B37), ("crc16-arc", 0xBB3D),
    ("sum8", sum(CHECK) & 0xFF), ("xor8", 0x31 ^ 0x32 ^ 0x33 ^ 0x34 ^ 0x35 ^ 0x36 ^ 0x37 ^ 0x38 ^ 0x39),
])
def test_checksum_known_vectors(app, algorithm, expected):
    out = call(app, B + "checksum", {"data": CHECK}, algorithm=algorithm)
    assert out["value"] == expected
    width = {"crc32": 4, "adler32": 4}.get(algorithm, 2 if algorithm.startswith("crc16") else 1)
    assert out["data"] == expected.to_bytes(width, "big")


def test_checksum_byte_order(app):
    out = call(app, B + "checksum", {"data": CHECK}, algorithm="crc16-modbus", byteorder="little")
    assert out["data"] == b"\x37\x4b"  # Modbus RTU sends the CRC low byte first
    with pytest.raises(NodeError):
        call(app, B + "checksum", {"data": "text"})


def test_bytes_length(app):
    assert call(app, B + "length", {"data": b"abc"}) == {"length": 3}
    with pytest.raises(NodeError):
        call(app, B + "length", {"data": "abc"})

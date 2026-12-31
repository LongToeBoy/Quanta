from __future__ import annotations

from quanta.sdk import NodeError, Parameter

MAX_BYTES = 100_000_000
ORDER = Parameter("choice", default="big", choices=["big", "little"], description="byte order")


def as_bytes(v, name: str = "data") -> bytes:
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v)
    raise NodeError(f"'{name}' must be bytes, got {type(v).__name__}")


def as_int(v, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise NodeError(f"'{name}' must be an integer, got {type(v).__name__}")
    return v


def parse_hex(s: str, name: str = "hex") -> bytes:
    """'DE AD be:ef', '0xdeadbeef' -> b'\\xde\\xad\\xbe\\xef'."""
    t = s.strip()
    if t[:2].lower() == "0x":
        t = t[2:]
    for sep in (" ", ":", "-", "_", "\n", "\r", "\t", ","):
        t = t.replace(sep, "")
    try:
        return bytes.fromhex(t)
    except ValueError:
        raise NodeError(f"'{name}' is not valid hexadecimal: {s[:40]!r}") from None

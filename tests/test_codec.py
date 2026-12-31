"""ValueCodec: JSON-safe encoding through registered type serializers, never pickle."""
import json
import math

import numpy as np
import pytest

from quanta.sdk import CodecError, Event, FileRef, Resource, ValueCodec


def test_roundtrip_native_and_tagged(app):
    c = ValueCodec(app.types)
    value = {"a": [1, 2.5, None, True, "x"], "nan": float("nan"), "inf": float("-inf"), "raw": b"\x00\xff",
             "$weird": 1, 3: "int key", "t": (1, 2), "np": np.int64(7), "f": FileRef("a/b.txt", "text/plain"),
             "e": Event("tick", payload={"k": 1}, time=2.0, tick=3)}
    enc = c.encode(value)
    text = json.dumps(enc, allow_nan=False)  # strictly JSON
    back = c.decode(json.loads(text))
    assert back["a"] == [1, 2.5, None, True, "x"] and math.isnan(back["nan"]) and back["inf"] == float("-inf")
    assert back["raw"] == b"\x00\xff" and back["$weird"] == 1 and back[3] == "int key" and back["t"] == [1, 2]
    assert back["np"] == 7 and back["f"] == FileRef("a/b.txt", "text/plain")
    assert back["e"].name == "tick" and back["e"].payload == {"k": 1} and back["e"].tick == 3
    plain = {"x": 1, "y": [1, 2]}
    assert c.encode(plain) == plain  # JSON-native data is not wrapped


def test_registered_extension_types(app):
    c = ValueCodec(app.types)
    a = np.arange(12, dtype=np.float32).reshape(3, 4)
    enc = c.encode(a)
    assert enc["$type"] == "quanta.numpy.ndarray"
    b = c.decode(json.loads(json.dumps(enc)))
    assert b.dtype == np.float32 and b.shape == (3, 4) and np.array_equal(a, b)


def test_refuses_resources_unknown_values_and_tags(app):
    c = ValueCodec(app.types)

    class Thing:
        pass

    with pytest.raises(CodecError, match="live resource"):
        c.encode(Resource("x"))
    with pytest.raises(CodecError, match="no registered serializer"):
        c.encode({"k": Thing()})
    with pytest.raises(CodecError, match="unknown type"):
        c.decode({"$type": "builtins.eval", "value": "1"})
    with pytest.raises(CodecError, match="unknown tag"):
        c.decode({"$pickle": "gASV"})
    with pytest.raises(CodecError, match="no registered deserializer"):
        c.decode({"$type": "core.int", "value": 1})


def test_large_arrays_use_compact_bytes(app):
    c = ValueCodec(app.types)
    a = np.random.default_rng(1).integers(0, 255, (48, 64, 3), dtype=np.uint8)
    enc = c.encode(a)
    assert "$bytes" in enc["value"]["bytes"] and len(json.dumps(enc)) < a.size * 1.5
    b = c.decode(json.loads(json.dumps(enc)))
    assert np.array_equal(a, b) and b.dtype == np.uint8
    with pytest.raises(CodecError):
        c.decode({"$type": "quanta.numpy.ndarray", "value": {"dtype": "object", "shape": [1], "bytes": {"$bytes": "AA=="}}})


def test_audio_block_and_video_frame_roundtrip(app):
    c = ValueCodec(app.types)
    block_t = app.types.get("quanta.audio.block")
    frame_t = app.types.get("quanta.video.frame")
    block = block_t.deserialize({"samples": np.linspace(-1, 1, 200, dtype=np.float32).reshape(100, 2),
                                 "sample_rate": 8000, "time": 1.5, "sequence": 3})
    frame = frame_t.deserialize({"image": np.full((4, 5, 3), 7, np.uint8), "color": "rgb", "sequence": 2,
                                 "fps": 30.0, "source": "sim"})
    back = c.decode(json.loads(json.dumps(c.encode({"b": block, "f": frame}), allow_nan=False)))
    b, f = back["b"], back["f"]
    assert b.sample_rate == 8000 and b.time == 1.5 and b.sequence == 3 and b.samples.shape == (100, 2)
    assert np.array_equal(b.samples, block.samples) and not b.samples.flags.writeable
    assert f.color == "rgb" and f.fps == 30.0 and f.source == "sim" and np.array_equal(f.image, frame.image)

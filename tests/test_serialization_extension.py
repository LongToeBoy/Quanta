"""quanta.serialization: JSON, CSV and MessagePack, with strict handling of bad input."""
from __future__ import annotations

import pytest

from quanta.sdk import NodeError

from nodekit import call

S = "quanta.serialization."


def test_json_round_trip(app):
    v = {"a": [1, 2.5, None, True], "b": "é"}
    text = call(app, S + "json_serialize", {"value": v})["text"]
    assert call(app, S + "json_parse", {"text": text}) == {"value": v}
    assert call(app, S + "json_parse", {"text": b'{"x": 1}'}) == {"value": {"x": 1}}
    assert "\n" in call(app, S + "json_serialize", {"value": v}, indent=2)["text"]
    assert call(app, S + "json_serialize", {"value": {"b": 1, "a": 2}}, sort_keys=True)["text"] == '{"a":2,"b":1}'


def test_json_rejects_bad_input(app):
    for bad in ("{", "", "[1,]", "NaN", '{"a": Infinity}'):
        with pytest.raises(NodeError):
            call(app, S + "json_parse", {"text": bad})
    assert call(app, S + "json_parse", {"text": "NaN"}, allow_nan=True)["value"] != 0
    with pytest.raises(NodeError):
        call(app, S + "json_parse", {"text": 5})
    for bad in (float("nan"), {1, 2}, object()):
        with pytest.raises(NodeError):
            call(app, S + "json_serialize", {"value": bad})
    assert call(app, S + "json_serialize", {"value": {1, 2}}, fallback="string")["text"].startswith('"')


def test_csv(app):
    text = "name,n\nb,2\na,1.5\n\nc,x\n"
    out = call(app, S + "csv_parse", {"text": text})
    assert out["columns"] == ["name", "n"]
    assert out["rows"] == [{"name": "b", "n": 2}, {"name": "a", "n": 1.5}, {"name": "c", "n": "x"}]
    raw = call(app, S + "csv_parse", {"text": "1;2\n3;4"}, header=False, delimiter="semicolon", convert=False)
    assert raw["rows"] == [["1", "2"], ["3", "4"]]
    with pytest.raises(NodeError):
        call(app, S + "csv_parse", {"text": "a,b\n1,2,3\n"}, strict=True)
    back = call(app, S + "csv_serialize", {"rows": [{"name": "x", "n": 1}, {"name": "y,z", "n": 2}]})["text"]
    assert back == 'name,n\nx,1\n"y,z",2\n'
    assert call(app, S + "csv_parse", {"text": back}, convert=False)["rows"][1] == {"name": "y,z", "n": "2"}
    with pytest.raises(NodeError):
        call(app, S + "csv_serialize", {"rows": [1, 2]})


def test_msgpack(app):
    v = {"a": [1, 2.5, None, True, "s"], "b": b"\x00\xff"}
    data = call(app, S + "msgpack_encode", {"value": v})["data"]
    assert isinstance(data, bytes)
    assert call(app, S + "msgpack_decode", {"data": data}) == {"value": v}
    import msgpack
    ext = msgpack.packb(msgpack.ExtType(5, b"zz"))
    with pytest.raises(NodeError, match="extension"):
        call(app, S + "msgpack_decode", {"data": ext})
    with pytest.raises(NodeError):
        call(app, S + "msgpack_decode", {"data": b"\xc1"})  # never-used byte
    with pytest.raises(NodeError):
        call(app, S + "msgpack_decode", {"data": data + b"\x01"})  # trailing data
    with pytest.raises(NodeError):
        call(app, S + "msgpack_encode", {"value": object()})

"""quanta.string: every node, edge cases, and failure through the ordinary error mechanism."""
from __future__ import annotations

import pytest

from quanta.sdk import NodeError

from conftest import wf


def call(app, name, inputs=None, **params):
    cls = app.nodes.get(f"quanta.string.{name}")
    assert cls is not None, name
    return cls(params).process(inputs or {}, None)


def test_all_nodes_registered_under_strings(app):
    rec = app.extensions.records["quanta.string"] if hasattr(app, "extensions") else None
    ids = [e.cls.identifier for e in app.nodes.all() if e.owner == "quanta.string"]
    assert len(ids) == 22
    assert {app.nodes.get(i).category for i in ids} == {"Strings"}
    assert all(app.nodes.get(i).description for i in ids)
    assert rec is None or rec.status == "loaded"


def test_constant_and_concatenate(app):
    assert call(app, "constant", value="hi") == {"value": "hi"}
    assert call(app, "constant") == {"value": ""}
    assert call(app, "concatenate", {"first": "a", "second": "b"}) == {"text": "ab"}
    assert call(app, "concatenate", {"first": "a", "second": "b", "third": "c"}, separator="-") == {"text": "a-b-c"}


def test_format(app):
    assert call(app, "format", {"values": {"n": "x", "v": 2.5}}, template="{n}={v:.2f} {{ok}}") == \
        {"text": "x=2.50 {ok}"}
    assert call(app, "format", {"values": {"a": 1}, "template": "<{a}>"}, template="ignored") == {"text": "<1>"}
    assert call(app, "format", {}, template="plain") == {"text": "plain"}
    for bad in ("{}", "{0}", "{a.__class__}", "{a[0]}"):
        with pytest.raises(NodeError, match="not allowed"):
            call(app, "format", {"values": {"a": [1]}}, template=bad)
    with pytest.raises(NodeError, match="missing"):
        call(app, "format", {"values": {}}, template="{name}")
    with pytest.raises(NodeError, match="invalid template"):
        call(app, "format", {"values": {}}, template="{unclosed")
    with pytest.raises(NodeError, match="cannot format"):
        call(app, "format", {"values": {"a": "s"}}, template="{a:d}")


def test_split_join(app):
    assert call(app, "split", {"text": "a,b,,c"}) == {"parts": ["a", "b", "", "c"], "count": 4}
    assert call(app, "split", {"text": "  a  b "}, separator="") == {"parts": ["a", "b"], "count": 2}
    assert call(app, "split", {"text": "a:b:c"}, separator=":", max_splits=1)["parts"] == ["a", "b:c"]
    assert call(app, "split", {"text": "a;b", "separator": ";"})["parts"] == ["a", "b"]
    assert call(app, "join", {"items": ["a", "b"]}, separator=" + ") == {"text": "a + b"}
    assert call(app, "join", {"items": ()}) == {"text": ""}
    with pytest.raises(NodeError, match="item 1"):
        call(app, "join", {"items": ["a", 2]})
    assert call(app, "join", {"items": ["a", 2, None]}, convert=True) == {"text": "a,2,None"}


def test_replace_and_slice(app):
    assert call(app, "replace", {"text": "aaa"}, old="a", new="b", count=2) == {"text": "bba", "replacements": 2}
    assert call(app, "replace", {"text": "aaa", "old": "aa", "new": "x"}) == {"text": "xa", "replacements": 1}
    with pytest.raises(NodeError, match="empty"):
        call(app, "replace", {"text": "a"})
    assert call(app, "slice", {"text": "hello"}, start=1, stop=3) == {"text": "el"}
    assert call(app, "slice", {"text": "hello"}, start=-3) == {"text": "llo"}
    assert call(app, "slice", {"text": "hello"}, step=-1) == {"text": "olleh"}
    assert call(app, "slice", {"text": "hi", "start": 5}) == {"text": ""}
    with pytest.raises(NodeError, match="step"):
        call(app, "slice", {"text": "hi"}, step=0)


def test_length_trim_case(app):
    assert call(app, "length", {"text": "héllo"}) == {"length": 5}
    assert call(app, "length", {"text": ""}) == {"length": 0}
    assert call(app, "trim", {"text": "  a \n"}) == {"text": "a"}
    assert call(app, "trim", {"text": "xxaxx"}, characters="x", side="start") == {"text": "axx"}
    assert call(app, "trim", {"text": " a "}, side="end") == {"text": " a"}
    assert call(app, "uppercase", {"text": "straße"}) == {"text": "STRASSE"}
    assert call(app, "lowercase", {"text": "ÀB"}) == {"text": "àb"}
    assert call(app, "title_case", {"text": "hello wORLD"}) == {"text": "Hello World"}
    with pytest.raises(NodeError, match="must be a string"):
        call(app, "uppercase", {"text": 3})


def test_tests_and_find(app):
    assert call(app, "contains", {"text": "Hello"}, substring="ell") == {"result": True}
    assert call(app, "contains", {"text": "Hello", "substring": "HELL"}) == {"result": False}
    assert call(app, "contains", {"text": "Hello", "substring": "HELL"}, case_sensitive=False) == {"result": True}
    assert call(app, "contains", {"text": "x"}) == {"result": True}
    assert call(app, "starts_with", {"text": "prefix-x"}, prefix="prefix") == {"result": True}
    assert call(app, "ends_with", {"text": "a.TXT"}, suffix=".txt", case_sensitive=False) == {"result": True}
    assert call(app, "find", {"text": "abcabc"}, substring="c") == {"index": 2, "found": True}
    assert call(app, "find", {"text": "abcabc"}, substring="c", from_end=True) == {"index": 5, "found": True}
    assert call(app, "find", {"text": "abcabc"}, substring="c", start=3) == {"index": 5, "found": True}
    assert call(app, "find", {"text": "abc"}, substring="z") == {"index": -1, "found": False}


def test_regex(app):
    out = call(app, "regex_match", {"text": "a1 b22 c333"}, pattern=r"(?P<l>[a-z])(\d+)")
    assert out == {"matched": True, "match": "a1", "groups": ["a", "1"], "named": {"l": "a"},
                   "all": ["a1", "b22", "c333"]}
    assert call(app, "regex_match", {"text": "x"}, pattern=r"\d")["matched"] is False
    assert call(app, "regex_match", {"text": "ABC"}, pattern="b", ignore_case=True)["match"] == "B"
    assert call(app, "regex_match", {"text": "a\nb"}, pattern="^b", multiline=True)["matched"]
    assert call(app, "regex_match", {"text": "a\nb"}, pattern="a.b", dot_all=True)["matched"]
    with pytest.raises(NodeError, match="invalid regular expression"):
        call(app, "regex_match", {"text": "x"}, pattern="(")
    with pytest.raises(NodeError, match="empty"):
        call(app, "regex_match", {"text": "x"})
    assert call(app, "regex_replace", {"text": "a1b2"}, pattern=r"(\d)", replacement=r"<\1>") == \
        {"text": "a<1>b<2>", "replacements": 2}
    assert call(app, "regex_replace", {"text": "aaa"}, pattern="a", replacement="b", count=1)["text"] == "baa"
    with pytest.raises(NodeError, match="invalid replacement"):
        call(app, "regex_replace", {"text": "a"}, pattern="a", replacement=r"\9")


def test_encodings_and_url(app):
    assert call(app, "encode", {"text": "é"}) == {"data": b"\xc3\xa9"}
    assert call(app, "encode", {"text": "é"}, encoding="ascii", errors="replace") == {"data": b"?"}
    with pytest.raises(NodeError, match="cannot encode"):
        call(app, "encode", {"text": "é"}, encoding="ascii")
    with pytest.raises(NodeError, match="unknown encoding"):
        call(app, "encode", {"text": "a"}, encoding="no-such-codec")
    assert call(app, "decode", {"data": b"\xef\xbb\xbfhi"}, encoding="utf-8-sig") == {"text": "hi"}
    assert call(app, "decode", {"data": bytearray(b"\xff")}, errors="replace") == {"text": "\ufffd"}
    with pytest.raises(NodeError, match="cannot decode"):
        call(app, "decode", {"data": b"\xff"})
    assert call(app, "url_encode", {"text": "a b/é&"}) == {"text": "a%20b%2F%C3%A9%26"}
    assert call(app, "url_encode", {"text": "a b/"}, safe="/", plus_spaces=True) == {"text": "a+b/"}
    assert call(app, "url_decode", {"text": "a%20b+c"}) == {"text": "a b+c"}
    assert call(app, "url_decode", {"text": "a%20b+c"}, plus_spaces=True) == {"text": "a b c"}
    with pytest.raises(NodeError, match="invalid percent-encoded"):
        call(app, "url_decode", {"text": "%ff"})
    assert call(app, "url_decode", {"text": "%ff"}, lenient=True) == {"text": "\ufffd"}


def test_string_pipeline_and_error_event(app):
    w = wf([("src", "quanta.string.constant", {"value": " Hello, World "}),
            ("trim", "quanta.string.trim", {}), ("up", "quanta.string.uppercase", {}),
            ("rx", "quanta.string.regex_match", {"pattern": "("}),
            ("log", "quanta.timing.event_counter", {})],
           [("src.value", "trim.text"), ("trim.text", "up.text"), ("up.text", "rx.text"), ("rx.@error", "log.in")])
    res = app.engine.run_sync(w, retain_all=True)
    assert res.outputs["up"]["text"] == "HELLO, WORLD"
    assert res.nodes["rx"].state == "failed" and "invalid regular expression" in res.nodes["rx"].error


def test_runtime_mutable_parameters(app):
    cls = app.nodes.get("quanta.string.replace")
    inst = cls({"old": "a", "new": "b"})
    inst.set_parameter("new", "c")
    assert inst.process({"text": "a"}, None)["text"] == "c"

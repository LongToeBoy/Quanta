"""String nodes.

Convention: a setting that is both a parameter and an optional data input of the same name uses
the input value when the input is connected and has a value, otherwise the parameter. Invalid
values raise NodeError, which fails the activation and fires @error like any other node failure.
"""
from __future__ import annotations

import re
import string
import urllib.parse
from functools import lru_cache
from typing import Any

from quanta.sdk import Input, Node, NodeError, Output, Parameter

CATEGORY = "Strings"
ERRORS = ("strict", "replace", "ignore", "backslashreplace", "xmlcharrefreplace")
DECODE_ERRORS = ("strict", "replace", "ignore", "backslashreplace")


def _str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise NodeError(f"'{name}' must be a string, got {type(value).__name__}")
    return value


class _StringNode(Node):
    """Shared helpers. Not registered."""
    run_in_thread = False

    def arg(self, inputs: dict, name: str) -> Any:
        """The connected input value if present, else the parameter of the same name."""
        if name in inputs and inputs[name] is not None:
            return inputs[name]
        return self.parameters.get(name)


def _text_in(desc: str = "Input text") -> dict:
    return {"text": Input("core.string", desc)}


# ----- values -----

class StringConstant(_StringNode):
    """Publishes the configured string."""
    identifier = "quanta.string.constant"
    display_name = "String"
    description = "Publishes the configured string. Change it while running; the next activation uses the new value."
    category = CATEGORY
    outputs = {"value": Output("core.string", "The configured string")}
    parameters = {"value": Parameter("text", default="", description="String to publish", runtime_mutable=True)}

    def process(self, inputs, context):
        return {"value": self.parameters["value"] or ""}


class Concatenate(_StringNode):
    """first + separator + second (+ separator + third, when connected)."""
    identifier = "quanta.string.concatenate"
    display_name = "Concatenate"
    description = ("Joins 'first', 'second' and, when connected, 'third', in that order, with 'separator' "
                   "between consecutive parts.")
    category = CATEGORY
    inputs = {"first": Input("core.string", "First part"), "second": Input("core.string", "Second part"),
              "third": Input("core.string", "Optional third part", optional=True)}
    outputs = {"text": Output("core.string", "Combined string")}
    parameters = {"separator": Parameter("string", default="", description="Inserted between parts",
                                         runtime_mutable=True)}

    def process(self, inputs, context):
        parts = [_str(inputs["first"], "first"), _str(inputs["second"], "second")]
        if inputs.get("third") is not None:
            parts.append(_str(inputs["third"], "third"))
        return {"text": (self.parameters["separator"] or "").join(parts)}


class _Fields(string.Formatter):
    pass


@lru_cache(maxsize=256)
def _template_fields(template: str) -> tuple[str, ...]:
    """Named fields of a str.format template. Positional fields and attribute/index access are rejected."""
    names = []
    try:
        parsed = list(_Fields().parse(template))
    except ValueError as exc:
        raise NodeError(f"invalid template: {exc}") from None
    for _, field, spec, _ in parsed:
        if field is None:
            continue
        if not field.isidentifier():
            raise NodeError(f"template field '{{{field}}}' is not allowed: use named fields such as {{name}} "
                            "(no positional fields, attribute or index access)")
        if spec and ("{" in spec):
            raise NodeError(f"nested replacement fields in the format spec of '{field}' are not supported")
        names.append(field)
    return tuple(names)


class Format(_StringNode):
    """str.format with named fields from a dictionary."""
    identifier = "quanta.string.format"
    display_name = "Format"
    description = ("Fills a template such as 'Hello {name}, total {total:.2f}' from the 'values' dictionary "
                   "using Python str.format rules. Only named fields are allowed; '{{' and '}}' produce "
                   "literal braces. A field missing from 'values' is an error.")
    category = CATEGORY
    inputs = {"values": Input("core.dict", "Field name -> value", optional=True),
              "template": Input("core.string", "Overrides the template parameter", optional=True)}
    outputs = {"text": Output("core.string", "Formatted string")}
    parameters = {"template": Parameter("text", default="", description="Template with {named} fields",
                                        runtime_mutable=True)}

    def process(self, inputs, context):
        template = _str(self.arg(inputs, "template") or "", "template")
        values = inputs.get("values") or {}
        fields = _template_fields(template)
        missing = sorted({f for f in fields if f not in values})
        if missing:
            raise NodeError(f"template fields missing from 'values': {missing}")
        try:
            return {"text": template.format_map({f: values[f] for f in fields})}
        except (ValueError, TypeError) as exc:
            raise NodeError(f"cannot format: {exc}") from None


# ----- lists -----

class Split(_StringNode):
    """str.split."""
    identifier = "quanta.string.split"
    display_name = "Split"
    description = ("Splits 'text' at each occurrence of 'separator' (Python str.split). An empty separator "
                   "splits on runs of whitespace and drops leading/trailing whitespace. 'max_splits' -1 means "
                   "no limit.")
    category = CATEGORY
    inputs = {**_text_in(), "separator": Input("core.string", "Overrides the separator parameter", optional=True)}
    outputs = {"parts": Output("core.list", "List of strings"), "count": Output("core.int", "Number of parts")}
    parameters = {"separator": Parameter("string", default=",", runtime_mutable=True),
                  "max_splits": Parameter("int", default=-1, minimum=-1, runtime_mutable=True)}

    def process(self, inputs, context):
        text = _str(inputs["text"], "text")
        sep = _str(self.arg(inputs, "separator") or "", "separator")
        parts = text.split(sep or None, self.parameters["max_splits"])
        return {"parts": parts, "count": len(parts)}


class Join(_StringNode):
    """separator.join(items)."""
    identifier = "quanta.string.join"
    display_name = "Join"
    description = ("Joins a list of strings with 'separator'. Every item must be a string unless "
                   "'convert' is on, in which case items are converted with str().")
    category = CATEGORY
    inputs = {"items": Input("core.list", "List of strings")}
    outputs = {"text": Output("core.string", "Joined string")}
    parameters = {"separator": Parameter("string", default=",", runtime_mutable=True),
                  "convert": Parameter("bool", default=False, description="Convert non-string items with str()",
                                       runtime_mutable=True)}

    def process(self, inputs, context):
        items = list(inputs["items"])
        if self.parameters["convert"]:
            items = [i if isinstance(i, str) else str(i) for i in items]
        else:
            for n, i in enumerate(items):
                if not isinstance(i, str):
                    raise NodeError(f"item {n} is {type(i).__name__}, not a string (enable 'convert')")
        return {"text": (self.parameters["separator"] or "").join(items)}


# ----- edits -----

class Replace(_StringNode):
    """str.replace."""
    identifier = "quanta.string.replace"
    display_name = "Replace"
    description = ("Replaces occurrences of 'old' with 'new', left to right, non-overlapping. 'count' -1 "
                   "replaces all. An empty 'old' is an error.")
    category = CATEGORY
    inputs = {**_text_in(), "old": Input("core.string", "Overrides the old parameter", optional=True),
              "new": Input("core.string", "Overrides the new parameter", optional=True)}
    outputs = {"text": Output("core.string", "Result"),
               "replacements": Output("core.int", "Number of replacements made")}
    parameters = {"old": Parameter("string", default="", runtime_mutable=True),
                  "new": Parameter("string", default="", runtime_mutable=True),
                  "count": Parameter("int", default=-1, minimum=-1, runtime_mutable=True)}

    def process(self, inputs, context):
        text = _str(inputs["text"], "text")
        old = _str(self.arg(inputs, "old") or "", "old")
        new = _str(self.arg(inputs, "new") or "", "new")
        if not old:
            raise NodeError("'old' must not be empty")
        count = self.parameters["count"]
        found = text.count(old)
        made = found if count < 0 else min(found, count)
        return {"text": text.replace(old, new, count), "replacements": made}


class Slice(_StringNode):
    """text[start:stop:step]."""
    identifier = "quanta.string.slice"
    display_name = "Slice"
    description = ("Returns text[start:stop:step] with Python slicing rules: negative indices count from the "
                   "end, out-of-range indices are clipped, and an empty start or stop means the respective end. "
                   "'step' must not be 0.")
    category = CATEGORY
    inputs = {**_text_in(), "start": Input("core.int", "Overrides start", optional=True),
              "stop": Input("core.int", "Overrides stop", optional=True)}
    outputs = {"text": Output("core.string", "Substring")}
    parameters = {"start": Parameter("int", default=None, description="Empty = start of string", runtime_mutable=True),
                  "stop": Parameter("int", default=None, description="Empty = end of string", runtime_mutable=True),
                  "step": Parameter("int", default=1, runtime_mutable=True)}

    def process(self, inputs, context):
        step = self.parameters["step"]
        if step == 0:
            raise NodeError("'step' must not be 0")
        return {"text": _str(inputs["text"], "text")[self.arg(inputs, "start"):self.arg(inputs, "stop"):step]}


class Length(_StringNode):
    identifier = "quanta.string.length"
    display_name = "Length"
    description = "Number of Unicode code points in 'text' (Python len)."
    category = CATEGORY
    inputs = _text_in()
    outputs = {"length": Output("core.int", "Number of characters")}

    def process(self, inputs, context):
        return {"length": len(_str(inputs["text"], "text"))}


class Trim(_StringNode):
    identifier = "quanta.string.trim"
    display_name = "Trim"
    description = ("Removes characters from both ends, the start or the end (str.strip/lstrip/rstrip). An empty "
                   "'characters' removes whitespace; otherwise any of the listed characters are removed.")
    category = CATEGORY
    inputs = _text_in()
    outputs = {"text": Output("core.string", "Trimmed string")}
    parameters = {"side": Parameter("choice", default="both", choices=("both", "start", "end"), runtime_mutable=True),
                  "characters": Parameter("string", default="", runtime_mutable=True)}

    def process(self, inputs, context):
        text = _str(inputs["text"], "text")
        chars = self.parameters["characters"] or None
        side = self.parameters["side"]
        fn = text.strip if side == "both" else text.lstrip if side == "start" else text.rstrip
        return {"text": fn(chars)}


class _Case(_StringNode):
    inputs = _text_in()
    outputs = {"text": Output("core.string", "Converted string")}
    category = CATEGORY
    method = "upper"

    def process(self, inputs, context):
        return {"text": getattr(_str(inputs["text"], "text"), self.method)()}


class Uppercase(_Case):
    identifier = "quanta.string.uppercase"
    display_name = "Uppercase"
    description = "Unicode uppercase (str.upper). May change length, e.g. 'ß' becomes 'SS'."
    method = "upper"


class Lowercase(_Case):
    identifier = "quanta.string.lowercase"
    display_name = "Lowercase"
    description = "Unicode lowercase (str.lower)."
    method = "lower"


class TitleCase(_Case):
    identifier = "quanta.string.title_case"
    display_name = "Title Case"
    description = ("Python str.title: the first letter of every run of letters is uppercased and the rest "
                   "lowercased, so \"they're\" becomes \"They'Re\".")
    method = "title"


# ----- tests and search -----

class _Test(_StringNode):
    category = CATEGORY
    term = "substring"
    outputs = {"result": Output("core.bool", "True when the test passes")}
    parameters = {"case_sensitive": Parameter("bool", default=True, runtime_mutable=True)}

    def check(self, text: str, term: str) -> bool:
        raise NotImplementedError

    def process(self, inputs, context):
        text, term = _str(inputs["text"], "text"), _str(self.arg(inputs, self.term) or "", self.term)
        if not self.parameters["case_sensitive"]:
            text, term = text.casefold(), term.casefold()
        return {"result": self.check(text, term)}


def _test_ports(term: str, desc: str) -> dict:
    return {**_text_in(), term: Input("core.string", f"{desc} (overrides the parameter)", optional=True)}


class Contains(_Test):
    identifier = "quanta.string.contains"
    display_name = "Contains"
    description = "True when 'substring' occurs in 'text'. An empty substring is always found."
    inputs = _test_ports("substring", "Text to look for")
    parameters = {"substring": Parameter("string", default="", runtime_mutable=True), **_Test.parameters}

    def check(self, text, term):
        return term in text


class StartsWith(_Test):
    identifier = "quanta.string.starts_with"
    display_name = "Starts With"
    description = "True when 'text' begins with 'prefix'."
    term = "prefix"
    inputs = _test_ports("prefix", "Prefix")
    parameters = {"prefix": Parameter("string", default="", runtime_mutable=True), **_Test.parameters}

    def check(self, text, term):
        return text.startswith(term)


class EndsWith(_Test):
    identifier = "quanta.string.ends_with"
    display_name = "Ends With"
    description = "True when 'text' ends with 'suffix'."
    term = "suffix"
    inputs = _test_ports("suffix", "Suffix")
    parameters = {"suffix": Parameter("string", default="", runtime_mutable=True), **_Test.parameters}

    def check(self, text, term):
        return text.endswith(term)


class Find(_StringNode):
    identifier = "quanta.string.find"
    display_name = "Find"
    description = ("Index of the first (or, with 'from_end', the last) occurrence of 'substring' at or after "
                   "'start' (str.find/rfind). 'index' is -1 and 'found' False when absent.")
    category = CATEGORY
    inputs = _test_ports("substring", "Text to look for")
    outputs = {"index": Output("core.int", "Position, or -1"), "found": Output("core.bool", "Whether it occurs")}
    parameters = {"substring": Parameter("string", default="", runtime_mutable=True),
                  "start": Parameter("int", default=0, runtime_mutable=True),
                  "from_end": Parameter("bool", default=False, runtime_mutable=True)}

    def process(self, inputs, context):
        text, term = _str(inputs["text"], "text"), _str(self.arg(inputs, "substring") or "", "substring")
        fn = text.rfind if self.parameters["from_end"] else text.find
        i = fn(term, self.parameters["start"])
        return {"index": i, "found": i >= 0}


# ----- regular expressions -----

@lru_cache(maxsize=128)
def _compile(pattern: str, flags: int) -> re.Pattern:
    try:
        return re.compile(pattern, flags)
    except re.error as exc:
        raise NodeError(f"invalid regular expression: {exc}") from None


_REGEX_PARAMS = {
    "pattern": Parameter("string", default="", description="Python regular expression", runtime_mutable=True),
    "ignore_case": Parameter("bool", default=False, runtime_mutable=True),
    "multiline": Parameter("bool", default=False, description="^ and $ match at line breaks", runtime_mutable=True),
    "dot_all": Parameter("bool", default=False, description=". also matches newlines", runtime_mutable=True),
}


class _Regex(_StringNode):
    category = CATEGORY
    run_in_thread = True  # a pathological pattern must not block the event loop

    def regex(self, inputs) -> re.Pattern:
        p = self.parameters
        flags = (re.IGNORECASE if p["ignore_case"] else 0) | (re.MULTILINE if p["multiline"] else 0) \
            | (re.DOTALL if p["dot_all"] else 0)
        pattern = _str(self.arg(inputs, "pattern") or "", "pattern")
        if not pattern:
            raise NodeError("'pattern' must not be empty")
        return _compile(pattern, flags)


class RegexMatch(_Regex):
    identifier = "quanta.string.regex_match"
    display_name = "Regex Match"
    description = ("Searches 'text' with a Python regular expression (re.search). 'match' is the first match "
                   "('' when none), 'groups' its numbered groups (None for groups that did not participate), "
                   "'named' its named groups, 'all' every non-overlapping full match (re.finditer).")
    category = CATEGORY
    inputs = {**_text_in(), "pattern": Input("core.string", "Overrides the pattern parameter", optional=True)}
    outputs = {"matched": Output("core.bool", "Whether there is a match"),
               "match": Output("core.string", "First full match"),
               "groups": Output("core.list", "Groups of the first match"),
               "named": Output("core.dict", "Named groups of the first match"),
               "all": Output("core.list", "All full matches")}
    parameters = dict(_REGEX_PARAMS)

    def process(self, inputs, context):
        rx, text = self.regex(inputs), _str(inputs["text"], "text")
        m = rx.search(text)
        return {"matched": m is not None, "match": m.group(0) if m else "",
                "groups": list(m.groups()) if m else [], "named": m.groupdict() if m else {},
                "all": [x.group(0) for x in rx.finditer(text)]}


class RegexReplace(_Regex):
    identifier = "quanta.string.regex_replace"
    display_name = "Regex Replace"
    description = ("re.subn: replaces matches of 'pattern' with 'replacement', which may refer to groups as "
                   "\\1 or \\g<name>. 'count' 0 replaces all.")
    category = CATEGORY
    inputs = {**_text_in(), "pattern": Input("core.string", "Overrides the pattern parameter", optional=True),
              "replacement": Input("core.string", "Overrides the replacement parameter", optional=True)}
    outputs = {"text": Output("core.string", "Result"),
               "replacements": Output("core.int", "Number of substitutions")}
    parameters = {**_REGEX_PARAMS, "replacement": Parameter("string", default="", runtime_mutable=True),
                  "count": Parameter("int", default=0, minimum=0, runtime_mutable=True)}

    def process(self, inputs, context):
        rx, text = self.regex(inputs), _str(inputs["text"], "text")
        repl = _str(self.arg(inputs, "replacement") or "", "replacement")
        try:
            out, n = rx.subn(repl, text, count=self.parameters["count"])
        except (re.error, IndexError) as exc:
            raise NodeError(f"invalid replacement: {exc}") from None
        return {"text": out, "replacements": n}


# ----- encodings -----

def _codec_error(exc: Exception, what: str) -> NodeError:
    if isinstance(exc, LookupError):
        return NodeError(f"unknown {what}: {exc}")
    return NodeError(f"cannot {what}: {exc}")


class Encode(_StringNode):
    identifier = "quanta.string.encode"
    display_name = "Encode"
    description = ("str.encode: converts text to bytes with 'encoding' (any Python codec name). 'errors' "
                   "chooses what happens to unencodable characters; 'strict' fails the activation.")
    category = CATEGORY
    inputs = _text_in()
    outputs = {"data": Output("core.bytes", "Encoded bytes")}
    parameters = {"encoding": Parameter("string", default="utf-8", runtime_mutable=True),
                  "errors": Parameter("choice", default="strict", choices=ERRORS, runtime_mutable=True)}

    def process(self, inputs, context):
        try:
            return {"data": _str(inputs["text"], "text").encode(self.parameters["encoding"], self.parameters["errors"])}
        except (LookupError, UnicodeError) as exc:
            raise _codec_error(exc, "encoding" if isinstance(exc, LookupError) else "encode") from None


class Decode(_StringNode):
    identifier = "quanta.string.decode"
    display_name = "Decode"
    description = ("bytes.decode: converts bytes to text with 'encoding'. 'utf-8-sig' also removes a byte order "
                   "mark. 'strict' fails the activation on invalid input.")
    category = CATEGORY
    inputs = {"data": Input("core.bytes", "Bytes to decode")}
    outputs = {"text": Output("core.string", "Decoded text")}
    parameters = {"encoding": Parameter("string", default="utf-8", runtime_mutable=True),
                  "errors": Parameter("choice", default="strict", choices=DECODE_ERRORS, runtime_mutable=True)}

    def process(self, inputs, context):
        try:
            return {"text": bytes(inputs["data"]).decode(self.parameters["encoding"], self.parameters["errors"])}
        except (LookupError, UnicodeError) as exc:
            raise _codec_error(exc, "encoding" if isinstance(exc, LookupError) else "decode") from None


class UrlEncode(_StringNode):
    identifier = "quanta.string.url_encode"
    display_name = "URL Encode"
    description = ("Percent-encodes text as UTF-8 (urllib.parse.quote). Letters, digits and '_.-~' are never "
                   "encoded; characters in 'safe' are kept as-is. 'plus_spaces' encodes spaces as '+' "
                   "(quote_plus, for form/query values).")
    category = CATEGORY
    inputs = _text_in()
    outputs = {"text": Output("core.string", "Encoded text")}
    parameters = {"safe": Parameter("string", default="", runtime_mutable=True),
                  "plus_spaces": Parameter("bool", default=False, runtime_mutable=True)}

    def process(self, inputs, context):
        fn = urllib.parse.quote_plus if self.parameters["plus_spaces"] else urllib.parse.quote
        return {"text": fn(_str(inputs["text"], "text"), safe=self.parameters["safe"] or "")}


class UrlDecode(_StringNode):
    identifier = "quanta.string.url_decode"
    display_name = "URL Decode"
    description = ("Decodes %XX escapes as UTF-8 (urllib.parse.unquote, errors='strict' unless 'lenient'). "
                   "'plus_spaces' also turns '+' into spaces (unquote_plus).")
    category = CATEGORY
    inputs = _text_in()
    outputs = {"text": Output("core.string", "Decoded text")}
    parameters = {"plus_spaces": Parameter("bool", default=False, runtime_mutable=True),
                  "lenient": Parameter("bool", default=False, description="Replace invalid UTF-8 instead of failing",
                                       runtime_mutable=True)}

    def process(self, inputs, context):
        fn = urllib.parse.unquote_plus if self.parameters["plus_spaces"] else urllib.parse.unquote
        errors = "replace" if self.parameters["lenient"] else "strict"
        try:
            return {"text": fn(_str(inputs["text"], "text"), errors=errors)}
        except UnicodeDecodeError as exc:
            raise NodeError(f"invalid percent-encoded UTF-8: {exc}") from None


STRING_NODES = [StringConstant, Concatenate, Format, Split, Join, Replace, Slice, Length, Trim, Uppercase,
                Lowercase, TitleCase, Contains, StartsWith, EndsWith, Find, RegexMatch, RegexReplace, Encode,
                Decode, UrlEncode, UrlDecode]

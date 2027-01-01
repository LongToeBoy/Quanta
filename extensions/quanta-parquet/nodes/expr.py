"""A small, safe filter language compiled to Arrow expressions (never ``eval``).

    close > 10 and symbol in ['AAPL', 'MSFT']
    timestamp >= '2024-01-02T09:30:00' and not (volume is null)
    `open time` between 1.5 and 2

Operators: ``== != < <= > >=``, ``in [..]``, ``not in [..]``, ``between a and b``, ``is null``,
``is not null``, ``and``, ``or``, ``not`` and parentheses. Identifiers are column names;
quote names containing spaces with backticks. Strings use single or double quotes. A string
compared with a timestamp column is parsed as an ISO-8601 time (naive times are taken as UTC
when the column has a time zone). Literals are cast to the column's type when the schema is
known, so pushdown into Parquet row-group statistics works.
"""
from __future__ import annotations

import datetime as dt
import re

import pyarrow as pa
import pyarrow.dataset as ds

from quanta.sdk import NodeError

_TOKEN = re.compile(r"""\s*(?:
    (?P<num>[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?)|
    (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")|
    (?P<tick>`[^`]+`)|
    (?P<op>==|!=|<=|>=|<|>|=|\(|\)|\[|\]|,)|
    (?P<id>[A-Za-z_][A-Za-z0-9_.]*)
)""", re.X)
_KEYWORDS = {"and", "or", "not", "in", "is", "null", "between", "true", "false"}


def _tokens(text: str) -> list[tuple[str, object]]:
    out, i = [], 0
    text = text.strip()
    while i < len(text):
        m = _TOKEN.match(text, i)
        if not m or m.end() == i:
            raise NodeError(f"filter: unexpected text at position {i}: {text[i:i + 12]!r}")
        i = m.end()
        kind = m.lastgroup
        raw = m.group(kind)
        if kind == "num":
            out.append(("lit", float(raw) if re.search(r"[.eE]", raw) else int(raw)))
        elif kind == "str":
            out.append(("lit", bytes(raw[1:-1], "utf-8").decode("unicode_escape")))
        elif kind == "tick":
            out.append(("field", raw[1:-1]))
        elif kind == "op":
            out.append(("op", "==" if raw == "=" else raw))
        else:
            low = raw.lower()
            out.append(("kw", low) if low in _KEYWORDS else ("field", raw))
    return out


class _Lit:
    def __init__(self, value):
        self.value = value


class _Parser:
    def __init__(self, text: str, schema: pa.Schema | None):
        self.toks, self.i, self.schema = _tokens(text), 0, schema

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def accept(self, kind, value=None) -> bool:
        k, v = self.peek()
        if k == kind and (value is None or v == value):
            self.i += 1
            return True
        return False

    def expect(self, kind, value=None):
        if not self.accept(kind, value):
            raise NodeError(f"filter: expected {value or kind} but found {self.peek()[1]!r}")

    def parse(self):
        if not self.toks:
            raise NodeError("filter: the expression is empty")
        e = self.or_expr()
        if self.i != len(self.toks):
            raise NodeError(f"filter: unexpected {self.peek()[1]!r}")
        return e

    def or_expr(self):
        e = self.and_expr()
        while self.accept("kw", "or"):
            e = e | self.and_expr()
        return e

    def and_expr(self):
        e = self.not_expr()
        while self.accept("kw", "and"):
            e = e & self.not_expr()
        return e

    def not_expr(self):
        if self.accept("kw", "not"):
            return ~self.not_expr()
        return self.comparison()

    def operand(self):
        k, v = self.take()
        if k == "field":
            if self.schema is not None and self.schema.get_field_index(v) < 0:
                raise NodeError(f"filter: unknown column '{v}'; available: {', '.join(self.schema.names)}")
            return ds.field(v)
        if k == "lit":
            return _Lit(v)
        if k == "kw" and v in ("true", "false"):
            return _Lit(v == "true")
        if k == "kw" and v == "null":
            return _Lit(None)
        if k == "op" and v == "(":
            e = self.or_expr()
            self.expect("op", ")")
            return e
        raise NodeError(f"filter: unexpected {v!r}")

    def _type_of(self, e):
        if self.schema is None or not isinstance(e, ds.Expression):
            return None
        try:
            name = str(e).strip()
            return self.schema.field(name).type if self.schema.get_field_index(name) >= 0 else None
        except (KeyError, pa.ArrowInvalid):
            return None

    def lit(self, value, typ):
        """A scalar cast to the column type when known."""
        if typ is not None:
            try:
                if pa.types.is_timestamp(typ) and isinstance(value, str):
                    d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if typ.tz and d.tzinfo is None:
                        d = d.replace(tzinfo=dt.timezone.utc)
                    elif not typ.tz and d.tzinfo is not None:
                        d = d.astimezone(dt.timezone.utc).replace(tzinfo=None)
                    return pa.scalar(d, type=typ)
                if pa.types.is_date(typ) and isinstance(value, str):
                    return pa.scalar(dt.date.fromisoformat(value), type=typ)
                return pa.scalar(value, type=typ)
            except (ValueError, TypeError, pa.ArrowInvalid, pa.ArrowNotImplementedError) as e:
                raise NodeError(f"filter: {value!r} does not fit a {typ} column ({e})") from None
        return pa.scalar(value)

    def comparison(self):
        left = self.operand()
        k, v = self.peek()
        if k == "kw" and v == "is":
            self.take()
            neg = self.accept("kw", "not")
            self.expect("kw", "null")
            e = left.is_null()
            return ~e if neg else e
        neg = False
        if k == "kw" and v == "not" and self.toks[self.i + 1:self.i + 2] == [("kw", "in")]:
            self.take()
            neg = True
            k, v = self.peek()
        if k == "kw" and v == "in":
            self.take()
            self.expect("op", "[")
            items = []
            while not self.accept("op", "]"):
                op = self.operand()
                if not isinstance(op, _Lit):
                    raise NodeError("filter: 'in' takes a list of literals")
                items.append(op.value)
                self.accept("op", ",")
            typ = self._type_of(left)
            try:
                values = pa.array(items, type=typ) if typ is not None else pa.array(items)
            except (pa.ArrowInvalid, pa.ArrowTypeError, TypeError) as e:
                raise NodeError(f"filter: list does not fit the column type ({e})") from None
            e = left.isin(values)
            return ~e if neg else e
        if k == "kw" and v == "between":
            self.take()
            lo = self.operand()
            self.expect("kw", "and")
            hi = self.operand()
            typ = self._type_of(left)
            return (left >= self.lit(lo.value, typ)) & (left <= self.lit(hi.value, typ))
        if k == "op" and v in ("==", "!=", "<", "<=", ">", ">="):
            self.take()
            right = self.operand()
            if isinstance(left, _Lit) and isinstance(right, ds.Expression):
                left, right = right, left
                v = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(v, v)
            if isinstance(right, _Lit):
                if right.value is None:
                    return left.is_null() if v == "==" else ~left.is_null() if v == "!=" else pa.scalar(False)
                right = self.lit(right.value, self._type_of(left))
            return {"==": left == right, "!=": left != right, "<": left < right, "<=": left <= right,
                    ">": left > right, ">=": left >= right}[v]
        if isinstance(left, _Lit):
            raise NodeError("filter: a literal alone is not a condition")
        return left  # a boolean column


def compile_filter(text: str | None, schema: pa.Schema | None = None):
    """A dataset expression, or None when ``text`` is empty."""
    if text is None or not str(text).strip():
        return None
    return _Parser(str(text), schema).parse()

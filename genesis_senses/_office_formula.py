"""Exact decimal arithmetic for a small, statically bounded formula grammar."""

from decimal import (Clamped, Context, Decimal, DecimalException, DivisionByZero, Inexact,
                     InvalidOperation, Overflow, Subnormal, Underflow, localcontext)
import operator
import re


_NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?"
_SIGNED = re.compile(rf"[+-]?{_NUMBER}")
_TOKEN = re.compile(rf"[ \t]*(?:(?P<sum>SUM)(?=[ \t]*\()|(?P<ref>\$?[A-Z]{{1,3}}\$?[1-9][0-9]{{0,6}})|"
                    rf"(?P<number>{_NUMBER})|(?P<operator>[+*/():\-]))", re.IGNORECASE | re.ASCII)
_OPERATIONS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}
_MAX_EXPRESSION, _MAX_TOKENS, _MAX_DEPTH = 256, 64, 8
_MAX_CELL_USES = 64
_CONTEXT = Context(prec=34, Emax=64, Emin=-64, traps=[Clamped, DivisionByZero, Inexact,
                                                   InvalidOperation, Overflow, Subnormal, Underflow])


class _Unsupported(ValueError):
    pass


def _decimal(raw):
    if type(raw) is not str or len(raw) > 128 or not _SIGNED.fullmatch(raw):
        raise _Unsupported("non_numeric_value")
    number = Decimal(raw)
    parts = number.as_tuple()
    if len(parts.digits) > _CONTEXT.prec or abs(parts.exponent) > 64 or (number and abs(number.adjusted()) > 64):
        raise _Unsupported("arithmetic_limit")
    return number


def _text(number):
    if number == 0:
        return "0"
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _tokens(expression):
    if type(expression) is not str:
        raise _Unsupported("unsupported_syntax")
    if len(expression) > _MAX_EXPRESSION:
        raise _Unsupported("formula_limit")
    expression = expression.strip(" \t")
    result = []
    position = 0
    while position < len(expression):
        token = _TOKEN.match(expression, position)
        if token is None:
            raise _Unsupported("unsupported_syntax")
        result.append((token.lastgroup, token.group(token.lastgroup)))
        if len(result) > _MAX_TOKENS:
            raise _Unsupported("formula_limit")
        position = token.end()
    return result + [("end", "")]


class _Parser:
    def __init__(self, expression, read_literal, rectangle):
        self.tokens = _tokens(expression)
        self.index = 0
        self.read_literal = read_literal
        self.rectangle = rectangle
        self.remaining_cells = _MAX_CELL_USES
        self.references = {}

    def _take(self):
        token = self.tokens[self.index]
        self.index += 1
        return token

    def _value(self):
        return self.tokens[self.index][1]

    def _expect(self, kind, value=None):
        actual, text = self._take()
        if actual != kind or (value is not None and value != text):
            raise _Unsupported("unsupported_syntax")
        return text

    def _reference(self, address):
        if not self.remaining_cells:
            raise _Unsupported("range_limit")
        self.remaining_cells -= 1
        if address not in self.references:
            raw = self.read_literal(address)
            if raw is None:
                raise _Unsupported("non_literal_reference")
            self.references[address] = _decimal(raw)
        return self.references[address]

    def _sum(self):
        self._expect("operator", "(")
        first = self._expect("ref")
        self._expect("operator", ":")
        end = self._expect("ref")
        self._expect("operator", ")")
        cells = self.rectangle(first.replace("$", ""), end.replace("$", ""))
        if cells is None:
            raise _Unsupported("invalid_range")
        size, addresses = cells
        if size > self.remaining_cells:
            raise _Unsupported("range_limit")
        return sum((self._reference(address) for address in addresses), Decimal(0))

    def _atom(self, depth):
        negative = False
        while self._value() in ("+", "-"):
            _, sign = self._take()
            negative ^= sign == "-"
        kind, text = self._take()
        if kind == "ref":
            result = self._reference(text.replace("$", "").upper())
        elif kind == "sum":
            result = self._sum()
        elif kind == "number":
            result = _decimal(text)
        elif text == "(":
            if depth >= _MAX_DEPTH:
                raise _Unsupported("formula_limit")
            result = self._expression(depth + 1)
            if self._take()[1] != ")":
                raise _Unsupported("unsupported_syntax")
        else:
            raise _Unsupported("unsupported_syntax")
        return result.copy_negate() if negative else result

    def _term(self, depth):
        result = self._atom(depth)
        while self._value() in ("*", "/"):
            _, symbol = self._take()
            result = _OPERATIONS[symbol](result, self._atom(depth))
        return result

    def _expression(self, depth):
        result = self._term(depth)
        while self._value() in ("+", "-"):
            _, symbol = self._take()
            result = _OPERATIONS[symbol](result, self._term(depth))
        return result

    def calculate(self):
        with localcontext(_CONTEXT):
            value = self._expression(0)
            if self._take()[0] != "end":
                raise _Unsupported("unsupported_syntax")
        return value


def check(expression, cache, *, cache_present, read_literal, rectangle):
    """Compare independently computed arithmetic with the original numeric cache."""
    cached = None
    parser = None
    try:
        if cache_present:
            cached = _decimal(cache)
        parser = _Parser(expression, read_literal, rectangle)
        computed = parser.calculate()
    except (DecimalException, _Unsupported) as error:
        reason = str(error) if isinstance(error, _Unsupported) else "arithmetic_limit"
        return {"status": "uncertain", "computed": None, "cached": _text(cached) if cached is not None else None,
                "references": list(parser.references) if parser is not None else [], "reason": reason}
    if cached is None:
        status = "missing_cache"
    else:
        status = "match" if computed == cached else "mismatch"
    return {"status": status, "computed": _text(computed), "cached": _text(cached) if cached is not None else None,
            "references": list(parser.references)}

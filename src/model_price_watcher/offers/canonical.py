"""mpw-canon-v1: the type-preserving tagged canonical encoding (AM-8 §1).

Every supported value becomes an immutable tagged tree of tuples, strings,
booleans and None. The tree serializes to one exact JSON text, and each digest
is SHA-256 over a domain prefix, a newline and that text.
"""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Union

Tagged = Union[tuple, str, bool, None]

DIGEST_PREFIXES: frozenset[str] = frozenset({
    "mpw-input-v1", "mpw-content-v1", "mpw-semantic-v1", "mpw-evaluation-v1",
    "mpw-identity-v1", "mpw-manifest-v1",
})


@dataclasses.dataclass(frozen=True)
class PreTagged:
    """A tree already produced by ``tag``; ``tag`` returns it unchanged."""

    tree: Tagged

    def __post_init__(self) -> None:
        _validate_tree(self.tree)


def _validate_tree(tree: object) -> None:
    """Raise TypeError unless ``tree`` is a well-formed, immutable mpw-canon-v1 tree:
    tuples only, known tags, canonical number and timestamp text, sorted unique keys."""
    if type(tree) is not tuple or not tree or type(tree[0]) is not str:
        raise TypeError("a tagged tree is a non-empty tuple starting with its tag")
    kind, rest = tree[0], tree[1:]
    if kind == "n":
        if rest:
            raise TypeError("a null tree is exactly ('n',)")
        return
    if kind in ("b", "s", "d", "t", "e", "a", "o") and len(rest) != 1:
        raise TypeError(f"a {kind!r} tree has exactly one payload")
    payload = rest[0] if len(rest) == 1 else None
    if kind == "b":
        if type(payload) is not bool:
            raise TypeError("a boolean tree holds a bool")
    elif kind == "s":
        if type(payload) is not str:
            raise TypeError("a string tree holds a str")
    elif kind == "e":
        if type(payload) is not str or not payload:
            raise TypeError("an enum tree holds a nonblank member name")
    elif kind == "d":
        if type(payload) is not str:
            raise TypeError("a number tree holds canonical number text")
        try:
            number = Decimal(payload)
            canonical = canonical_number(number)
        except (ArithmeticError, ValueError) as error:
            raise TypeError("a number tree holds canonical number text") from error
        if canonical != payload:
            raise TypeError("a number tree holds canonical number text")
    elif kind == "t":
        if type(payload) is not str:
            raise TypeError("a timestamp tree holds canonical timestamp text")
        try:
            parsed = datetime.strptime(payload, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
            canonical = canonical_timestamp(parsed)
        except ValueError as error:
            raise TypeError("a timestamp tree holds canonical timestamp text") from error
        if canonical != payload:
            raise TypeError("a timestamp tree holds canonical timestamp text")
    elif kind == "a":
        if type(payload) is not tuple:
            raise TypeError("an array tree holds a tuple of trees")
        for item in payload:
            _validate_tree(item)
    elif kind == "o":
        _validate_pairs(payload, sorted_keys=True)
    elif kind == "r":
        if len(rest) != 2 or type(rest[0]) is not str or not rest[0]:
            raise TypeError("a record tree is ('r', type_name, fields)")
        _validate_pairs(rest[1], sorted_keys=False)
    else:
        raise TypeError(f"unknown tag: {kind!r}")


def _validate_pairs(pairs: object, *, sorted_keys: bool) -> None:
    if type(pairs) is not tuple:
        raise TypeError("object and record members are a tuple of (name, tree) pairs")
    names = []
    for pair in pairs:
        if type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str:
            raise TypeError("object and record members are (name, tree) pairs")
        _validate_tree(pair[1])
        names.append(pair[0])
    if len(set(names)) != len(names):
        raise TypeError("object and record member names are unique")
    if sorted_keys and names != sorted(names):
        raise TypeError("object keys are sorted by code point")


def canonical_number(value: int | Decimal) -> str:
    """Zero is ``"0"``; otherwise ``<coefficient>e<exponent>`` with trailing zeros stripped."""
    if type(value) is int:
        value = Decimal(value)
    elif type(value) is not Decimal:
        raise TypeError("canonical number must be int or Decimal")
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError("canonical number must be finite")
    if all(digit == 0 for digit in digits):
        return "0"
    digits = list(digits)
    while digits[-1] == 0:
        digits.pop()
        exponent += 1
    scientific = exponent + len(digits) - 1
    if len(digits) == 1:
        coefficient = str(digits[0])
    else:
        coefficient = str(digits[0]) + "." + "".join(str(digit) for digit in digits[1:])
    prefix = "-" if sign else ""
    return f"{prefix}{coefficient}e{scientific}"


def canonical_timestamp(value: datetime) -> str:
    """An aware datetime, converted to UTC, as ``YYYY-MM-DDTHH:MM:SS.ffffffZ``."""
    if type(value) is not datetime:
        raise TypeError("canonical timestamp must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("canonical timestamp must be timezone-aware")
    try:
        utc = value.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("canonical timestamp is not representable in UTC") from error
    if utc.year < 1 or utc.year > 9999:
        raise ValueError("canonical timestamp year must be four digits")
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
        f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}"
        f".{utc.microsecond:06d}Z"
    )


def tag(value: object) -> Tagged:
    """Return the mpw-canon-v1 tagged tree for ``value``, detached from it."""
    kind = type(value)
    if value is None:
        return ("n",)
    if kind is PreTagged:
        return value.tree
    if isinstance(value, enum.Enum):
        return ("e", value.name)
    if kind is bool:
        return ("b", value)
    if kind is str:
        return ("s", value)
    if kind is int or kind is Decimal:
        return ("d", canonical_number(value))
    if kind is datetime:
        return ("t", canonical_timestamp(value))
    if kind is list or kind is tuple:
        return ("a", tuple(tag(item) for item in value))
    if kind is dict:
        for key in value:
            if type(key) is not str:
                raise TypeError("canonical object keys must be str")
        return ("o", tuple((key, tag(value[key])) for key in sorted(value)))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        if not kind.__dataclass_params__.frozen:
            raise TypeError("canonical records must be frozen dataclasses")
        return ("r", kind.__name__, tuple(
            (field.name, tag(getattr(value, field.name))) for field in dataclasses.fields(value)))
    raise TypeError(f"unsupported canonical value type: {kind.__name__}")


def encode_tagged(tree: Tagged) -> str:
    """Serialize a tagged tree to its exact canonical JSON text."""
    return json.dumps(tree, ensure_ascii=True, separators=(",", ":"))


def digest(prefix: str, tree: Tagged) -> str:
    """Lowercase hex SHA-256 of ``prefix + "\\n" + encode_tagged(tree)``."""
    if prefix not in DIGEST_PREFIXES:
        raise ValueError(f"unknown digest prefix: {prefix!r}")
    return hashlib.sha256((prefix + "\n" + encode_tagged(tree)).encode("utf-8")).hexdigest()

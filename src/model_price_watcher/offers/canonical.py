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

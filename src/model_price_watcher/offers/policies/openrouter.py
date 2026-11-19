"""OpenRouter v1 (Revision 2 §G.1; Amendment 1 AM-3, AM-9, AM-10, AM-11).

A stored row is first checked against a re-derivation of its retained raw
record by the accepted catalog parser (AM-11). Only a consistent row is
projected: one offer with input and output token list rates in USD per
million tokens, and every other pricing key kept uninterpreted.

No wall clock, no randomness, no float and no exception handling: an
unexpected error propagates.
"""

from __future__ import annotations

import json
from decimal import Decimal

from model_price_watcher.providers.openrouter import parse_catalog

from ..canonical import canonical_number


# ---------------------------------------------------------------------------
# The type-preserving JSON writer and comparison (AM-11 §1, §5)

def json_text(value: object) -> str:
    """Type-preserving JSON text with no whitespace and object keys sorted by code point.

    Numbers (exact ``int`` or ``Decimal``) are written in canonical number form.
    Raises TypeError for anything that is not JSON, ValueError for a non-finite Decimal."""
    kind = type(value)
    if value is None:
        return "null"
    if kind is bool:
        return "true" if value else "false"
    if kind is str:
        return json.dumps(value)
    if kind is int or kind is Decimal:
        return canonical_number(value)
    if kind is list or kind is tuple:
        return "[" + ",".join(json_text(item) for item in value) + "]"
    if kind is dict:
        for key in value:
            if type(key) is not str:
                raise TypeError("JSON object keys must be str")
        return "{" + ",".join(json.dumps(key) + ":" + json_text(value[key]) for key in sorted(value)) + "}"
    raise TypeError(f"not a JSON value: {kind.__name__}")


_NUMBER_TYPES = (int, Decimal)
_SCALAR_TYPES = (str, bool, type(None))


def same_json(first: object, second: object) -> bool:
    """True only when both values are in the same JSON category and equal within it.

    Numbers compare by Decimal value; strings, booleans and null by exact type
    and value; objects by key set and member; arrays item by item in order.
    Anything else is unequal to everything, itself included."""
    kind, other = type(first), type(second)
    if kind in _NUMBER_TYPES:
        return other in _NUMBER_TYPES and Decimal(first) == Decimal(second)
    if kind in _SCALAR_TYPES:
        return other is kind and first == second
    if kind is dict:
        return (other is dict and first.keys() == second.keys()
                and all(same_json(first[key], second[key]) for key in first))
    if kind is list:
        return (other is list and len(first) == len(second)
                and all(same_json(a, b) for a, b in zip(first, second)))
    return False

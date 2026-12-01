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
from ..identity import build_offer_state, offer_id, uninterpreted_field
from ..model import (
    IDENTITY_SCHEME, Applicability, BillingUnit, CommercialRole, Dimension, DimensionKind, EmittedOffer,
    NormalizedObservation, ObservationOutcome, OfferKey, PriceComponent, PriceGroup,
)
from ..values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, Value, known,
    malformed, missing, null,
)

POLICY = PolicyRef("mpw-offers-openrouter", 1)
SELLER_ID = "openrouter"
CHANNEL_ID = "openrouter.api"

# Declarations of policy version 1 (AM-3 §1–§2, AM-9 §3, AM-10 §1), consumed by U6.
# Changing any of them needs a new policy version.
PRIMARY_SCOPE = (DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS)
BILLING_SCOPE_ROOT = "$.pricing"
BILLING_SCOPE_COMPLETE = True
BILLING_SCOPE_LABEL = "openrouter_catalog_pricing_record"
CHARGE_POSSIBLE_FIELD_PATHS = ()
APPLICABILITY_REQUIREMENTS = ("execution_mode", "service_tier")
SUPPORTED_SCENARIOS = ()

UNEXPECTED_ADVERTISED_QUOTE = "openrouter_unexpected_advertised_quote"
REDERIVATION_REJECTED = "openrouter_rederivation_rejected"
OFFERING_ID_MISMATCH = "openrouter_offering_id_mismatch"
INPUT_COLUMN_MISMATCH = "openrouter_input_column_mismatch"
OUTPUT_COLUMN_MISMATCH = "openrouter_output_column_mismatch"
UNSUPPORTED_PRICING_MISMATCH = "openrouter_unsupported_pricing_mismatch"

TRANSFORM = "usd_per_token_to_usd_per_million"
INTERPRETED_KEYS = ("prompt", "completion")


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


# ---------------------------------------------------------------------------
# Row consistency (AM-11)

def _same_column(column: object, derived: object) -> bool:
    """Both None, or both numbers equal as Decimal values. None equals only None."""
    if column is None or derived is None:
        return column is None and derived is None
    if type(column) not in _NUMBER_TYPES or type(derived) not in _NUMBER_TYPES:
        return False
    return Decimal(column) == Decimal(derived)


def inconsistency(snapshot, row) -> str | None:
    """The first AM-11 reason the stored row disagrees with a re-derivation of its raw record, else None."""
    if row.advertised_quote is not None:
        return UNEXPECTED_ADVERTISED_QUOTE
    text = '{"data":[' + json_text(row.source_record) + ']}'
    parsed = parse_catalog(text, observed_at=row.observed_at, source=snapshot.source)
    if not parsed.accepted or len(parsed.observations) != 1:
        return REDERIVATION_REJECTED
    (derived,) = parsed.observations
    if derived.offering_id != row.offering_id:
        return OFFERING_ID_MISMATCH
    if not _same_column(row.input_per_million, derived.input_usd_per_million):
        return INPUT_COLUMN_MISMATCH
    if not _same_column(row.output_per_million, derived.output_usd_per_million):
        return OUTPUT_COLUMN_MISMATCH
    if not same_json(row.conditions, derived.unsupported_pricing):
        return UNSUPPORTED_PRICING_MISMATCH
    return None


# ---------------------------------------------------------------------------
# Projection (G.1)

def _evidence(snapshot, row, field_path: str) -> EvidenceRef:
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, row.offering_id, snapshot.provider,
                       snapshot.source.location, snapshot.source.metadata["acquisition_contract"], field_path,
                       row.observed_at)


def _amount(pricing: dict, key: str, column: object) -> Value:
    if key not in pricing:
        return missing()
    if pricing[key] is None:
        return null()
    if column is not None:
        return known(column)
    return malformed(json_text(pricing[key]))


def _component(snapshot, row, pricing: dict, key: str, kind: DimensionKind, column: object) -> PriceComponent:
    provenance = ProvenanceRecord((_evidence(snapshot, row, "$.pricing." + key),),
                                  Origin(OriginKind.DERIVED, TRANSFORM), POLICY, None, "openrouter.v1." + key, ())
    return PriceComponent(Dimension(kind, None), CommercialRole.LIST, _amount(pricing, key, column), known("USD"),
                          known(BillingUnit("token", 1000000)), provenance)


def _display_name(raw: dict) -> Value:
    if "name" not in raw:
        return missing()
    name = raw["name"]
    if name is None:
        return null()
    if type(name) is str:
        return known(name)
    return malformed(json_text(name))


def interpret_row(snapshot, row) -> NormalizedObservation:
    """A consistent row as one offer with its input and output list rates; otherwise ROW_INCONSISTENT."""
    ref = _evidence(snapshot, row, "$")
    reason = inconsistency(snapshot, row)
    if reason is not None:
        return NormalizedObservation(ref, POLICY, ObservationOutcome.ROW_INCONSISTENT, reason, ())
    raw = row.source_record
    pricing = raw.get("pricing", {})
    components = (
        _component(snapshot, row, pricing, "prompt", DimensionKind.INPUT_TOKENS, row.input_per_million),
        _component(snapshot, row, pricing, "completion", DimensionKind.OUTPUT_TOKENS, row.output_per_million),
    )
    fields = tuple(uninterpreted_field("$.pricing[" + json.dumps(key) + "]", row.conditions[key],
                                       FieldClass.TERMS_POSSIBLE)
                   for key in pricing if key not in INTERPRETED_KEYS)
    offer_key = OfferKey(IDENTITY_SCHEME, SELLER_ID, CHANNEL_ID, row.offering_id, None)
    state = build_offer_state(offer_id(offer_key), price_groups=(PriceGroup(Applicability.unrepresented(), components),),
                              uninterpreted=fields)
    outcome = (ObservationOutcome.INTERPRETED if all(c.amount.is_known for c in components)
               else ObservationOutcome.PARTIAL)
    return NormalizedObservation(ref, POLICY, outcome, None, (EmittedOffer(offer_key, state, _display_name(raw)),))

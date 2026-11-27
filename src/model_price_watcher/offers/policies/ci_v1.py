"""Cheaper Inference v1 (Revision 2 §G.2; Amendment 1 AM-3, AM-6, AM-9, AM-10, AM-12 §5, AM-13).

A stored v1 row with an advertised quote becomes one offer with input and
output token list rates in USD per million tokens, taken from the quote as
the accepted parser wrote it. A row without a quote is evidence only. The
row is not re-derived from its raw record: storage validates every v1 row on
write and read, and the legacy event projection validates every frame again.

No wall clock, no randomness, no float and no exception handling: an
unexpected error propagates.
"""

from __future__ import annotations

from decimal import Decimal

from model_price_watcher.providers.cheaper_inference import PRICE_KIND, STREAM_ID, V1_INTERPRETATION_POLICY

from ..identity import build_offer_state, offer_id, uninterpreted_field
from ..model import (
    IDENTITY_SCHEME, Applicability, BillingUnit, CommercialRole, Condition, Dimension, DimensionKind,
    EmittedOffer, NormalizedObservation, ObservationOutcome, OfferKey, PriceComponent, PriceGroup,
    TimeRestriction,
)
from ..values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, Value, known,
    missing, not_represented, unknown,
)

POLICY = PolicyRef("mpw-offers-ci-v1", 1)
SELLER_ID = "cheaper_inference"
CHANNEL_ID = "cheaper_inference.api"
SOURCE_POLICY = V1_INTERPRETATION_POLICY

# Declarations of policy version 1 (AM-3 §1–§2, AM-6 §1, AM-9 §3, AM-10 §1), consumed by U6.
# Changing any of them needs a new policy version.
PRIMARY_SCOPE = (DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS)
BILLING_SCOPE_ROOT = None
BILLING_SCOPE_COMPLETE = False
PARTIAL_RATE_SCOPE_CODE = "ci_v1_advertised_base_token_rates"
CHARGE_POSSIBLE_FIELD_PATHS = ()
APPLICABILITY_REQUIREMENTS = ("execution_mode", "service_tier")
SUPPORTED_SCENARIOS = ()

# The price-bearing raw fields that the legacy conditions key leaves out, kept uninterpreted.
UNINTERPRETED_FIELDS = (
    "cache_read_per_million",
    "cache_write_per_million",
    "discount_percent",
    "reference_cache_read_per_million",
    "reference_cache_write_per_million",
    "reference_image_output_per_million",
    "reference_input_per_million",
    "reference_media_input_unit_price",
    "reference_media_prices",
    "reference_media_unit_price",
    "reference_output_per_million",
)

QUOTE_UNSUPPORTED = "ci_v1_quote_unsupported"
QUOTE_COMPONENT_UNKNOWN = "quote_component_unknown"

_UNEXPECTED_PRICE_COLUMN = "ci_v1_unexpected_price_column"
_QUOTE_BASIS_UNEXPECTED = "ci_v1_quote_basis_unexpected"
_QUOTE_AMOUNT_INVALID = "ci_v1_quote_amount_invalid"

_EXPECTED_BASIS = (
    ("stream_id", STREAM_ID),
    ("price_kind", PRICE_KIND),
    ("currency", "USD"),
    ("unit", "per_million_tokens"),
    ("billing_dimension", "text_token"),
    ("tier", "base"),
    ("interpretation_policy", V1_INTERPRETATION_POLICY),
)


def offer_key(offering_id: str) -> OfferKey:
    """The offer key of a Cheaper Inference offering: its exact offering id, nothing parsed."""
    return OfferKey(IDENTITY_SCHEME, SELLER_ID, CHANNEL_ID, offering_id, None)


# ---------------------------------------------------------------------------
# Row consistency (§D.4)

def _valid_amount(amount: object) -> bool:
    """None, or an exact finite Decimal that is not negative. Finiteness is tested first."""
    if amount is None:
        return True
    return type(amount) is Decimal and amount.is_finite() and amount >= 0


def inconsistency(snapshot, row) -> str | None:
    """The first reason the stored row is outside the v1 contract, else None."""
    if row.input_per_million is not None or row.output_per_million is not None:
        return _UNEXPECTED_PRICE_COLUMN
    quote = row.advertised_quote
    if quote is None:
        return None
    basis = quote.basis
    for name, expected in _EXPECTED_BASIS:
        value = getattr(basis, name)
        if type(value) is not str or value != expected:
            return _QUOTE_BASIS_UNEXPECTED
    if type(basis.conditions_key) is not str:
        return _QUOTE_BASIS_UNEXPECTED
    if not _valid_amount(quote.input_usd_per_million) or not _valid_amount(quote.output_usd_per_million):
        return _QUOTE_AMOUNT_INVALID
    return None


# ---------------------------------------------------------------------------
# Projection (G.2)

def _evidence(snapshot, row, field_path: str) -> EvidenceRef:
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, row.offering_id, snapshot.provider,
                       snapshot.source.location, snapshot.source.metadata["source_contract"], field_path,
                       row.observed_at)


def _amount(amount: Decimal | None) -> Value:
    return unknown(QUOTE_COMPONENT_UNKNOWN) if amount is None else known(amount)


def _component(snapshot, row, kind: DimensionKind, key: str, amount: Decimal | None) -> PriceComponent:
    provenance = ProvenanceRecord((_evidence(snapshot, row, "$." + key + "_per_million"),),
                                  Origin(OriginKind.SOURCE_DECLARED, None), POLICY, SOURCE_POLICY,
                                  "ci.v1." + key, ())
    return PriceComponent(Dimension(kind, None), CommercialRole.LIST, _amount(amount), known("USD"),
                          known(BillingUnit("token", 1000000)), provenance)


def _time_restriction(raw: dict) -> TimeRestriction:
    """AM-13: absent, null and any other value of ``available_until`` stay distinct."""
    if "available_until" not in raw:
        return TimeRestriction.none()
    if raw["available_until"] is None:
        return TimeRestriction.unresolved("$.available_until", "available_until_null_semantics_unestablished")
    return TimeRestriction.unresolved("$.available_until", "available_until_uninterpreted")


def interpret_row(snapshot, row) -> NormalizedObservation:
    """A consistent row with a quote as one offer with its input and output list rates; a consistent
    row without a quote as evidence only; any other row as ROW_INCONSISTENT."""
    ref = _evidence(snapshot, row, "$")
    reason = inconsistency(snapshot, row)
    if reason is not None:
        return NormalizedObservation(ref, POLICY, ObservationOutcome.ROW_INCONSISTENT, reason, ())
    quote = row.advertised_quote
    if quote is None:
        return NormalizedObservation(ref, POLICY, ObservationOutcome.EVIDENCE_ONLY, QUOTE_UNSUPPORTED, ())
    raw = row.source_record
    components = (
        _component(snapshot, row, DimensionKind.INPUT_TOKENS, "input", quote.input_usd_per_million),
        _component(snapshot, row, DimensionKind.OUTPUT_TOKENS, "output", quote.output_usd_per_million),
    )
    applicability = Applicability(not_represented(), not_represented(), not_represented(), not_represented(),
                                  not_represented(), not_represented(), _time_restriction(raw))
    basis = quote.basis
    conditions = (Condition("conditions_key", known(basis.conditions_key)),
                  Condition("price_kind", known(basis.price_kind)),
                  Condition("tier", known(basis.tier)))
    fields = tuple(uninterpreted_field("$." + name, raw[name], FieldClass.TERMS_POSSIBLE)
                   for name in UNINTERPRETED_FIELDS if name in raw)
    key = offer_key(row.offering_id)
    state = build_offer_state(offer_id(key), price_groups=(PriceGroup(applicability, components),),
                              conditions=conditions, uninterpreted=fields)
    outcome = (ObservationOutcome.INTERPRETED if all(c.amount.is_known for c in components)
               else ObservationOutcome.PARTIAL)
    return NormalizedObservation(ref, POLICY, outcome, None, (EmittedOffer(key, state, missing()),))

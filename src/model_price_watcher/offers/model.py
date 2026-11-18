"""Offer domain records for Gate 1b U1 (Revision 2 §C.3–C.6, AM-7 §1).

Only the types U1 needs live here (D11). Identity strings are exact: nothing
is normalized, case-folded, stripped or parsed.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime

from .canonical import PreTagged
from .values import FieldClass, ProvenanceRecord, Value, not_represented

IDENTITY_SCHEME = "mpw-offer-identity-v1"
_OFFER_ID_PREFIX = "mpwo1:"
_HEX_DIGITS = frozenset("0123456789abcdef")


def _require_identity_text(name: str, value: object) -> None:
    if type(value) is not str:
        raise TypeError(f"{name} must be str")
    if not value.strip():
        raise ValueError(f"{name} must be nonblank")
    if "\x00" in value:
        raise ValueError(f"{name} must not contain NUL")


class DiscriminatorKind(enum.Enum):
    EXECUTION_MODE_PRODUCT = "execution_mode_product"
    SERVICE_TIER_PRODUCT = "service_tier_product"
    PRICING_VARIANT_PRODUCT = "pricing_variant_product"
    ROUTE_PRODUCT = "route_product"
    SUBSCRIPTION_PRODUCT = "subscription_product"


@dataclass(frozen=True)
class ProductDiscriminator:
    kind: DiscriminatorKind
    value: str

    def __post_init__(self) -> None:
        if type(self.kind) is not DiscriminatorKind:
            raise TypeError("kind must be a DiscriminatorKind")
        _require_identity_text("discriminator value", self.value)


@dataclass(frozen=True)
class OfferKey:
    scheme: str
    seller_id: str
    commercial_channel_id: str
    exact_provider_catalog_id: str
    product_discriminator: ProductDiscriminator | None

    def __post_init__(self) -> None:
        if self.scheme != IDENTITY_SCHEME or type(self.scheme) is not str:
            raise ValueError(f"scheme must be {IDENTITY_SCHEME!r}")
        _require_identity_text("seller_id", self.seller_id)
        _require_identity_text("commercial_channel_id", self.commercial_channel_id)
        _require_identity_text("exact_provider_catalog_id", self.exact_provider_catalog_id)
        if self.product_discriminator is not None and type(self.product_discriminator) is not ProductDiscriminator:
            raise TypeError("product_discriminator must be a ProductDiscriminator or None")


@dataclass(frozen=True)
class ModelRef:
    seller_id: str
    commercial_channel_id: str
    exact_provider_catalog_id: str
    display_name: Value

    def __post_init__(self) -> None:
        _require_identity_text("seller_id", self.seller_id)
        _require_identity_text("commercial_channel_id", self.commercial_channel_id)
        _require_identity_text("exact_provider_catalog_id", self.exact_provider_catalog_id)
        if type(self.display_name) is not Value:
            raise TypeError("display_name must be a Value")

    def same_model(self, other: ModelRef) -> bool:
        """Exact equality of the three key fields; display_name never matters."""
        if type(other) is not ModelRef:
            raise TypeError("same_model compares ModelRef instances")
        return (self.seller_id == other.seller_id
                and self.commercial_channel_id == other.commercial_channel_id
                and self.exact_provider_catalog_id == other.exact_provider_catalog_id)


def _require_type(name: str, value: object, kind: type) -> None:
    if type(value) is not kind:
        raise TypeError(f"{name} must be {kind.__name__}")


def _require_nonblank(name: str, value: object) -> None:
    if type(value) is not str:
        raise TypeError(f"{name} must be str")
    if not value.strip():
        raise ValueError(f"{name} must be nonblank")


def _require_tuple_of(name: str, value: object, kind: type) -> None:
    if type(value) is not tuple or any(type(item) is not kind for item in value):
        raise TypeError(f"{name} must be a tuple of {kind.__name__}")


class DimensionKind(enum.Enum):
    INPUT_TOKENS = "input_tokens"
    OUTPUT_TOKENS = "output_tokens"
    CACHED_INPUT_READ = "cached_input_read"
    CACHE_WRITE = "cache_write"
    REQUEST = "request"
    IMAGE = "image"
    OTHER = "other"


@dataclass(frozen=True)
class Dimension:
    """A charge dimension; ``other`` names it only when ``kind`` is OTHER (D6)."""

    kind: DimensionKind
    other: str | None

    def __post_init__(self) -> None:
        _require_type("kind", self.kind, DimensionKind)
        if self.kind is DimensionKind.OTHER:
            if self.other is None:
                raise ValueError("an OTHER dimension requires a name")
            _require_nonblank("other", self.other)
        elif self.other is not None:
            raise ValueError("only an OTHER dimension carries a name")


class CommercialRole(enum.Enum):
    LIST = "list"
    EFFECTIVE = "effective"
    REFERENCE_CLAIM = "reference_claim"


@dataclass(frozen=True)
class BillingUnit:
    kind: str
    quantity: int

    def __post_init__(self) -> None:
        _require_nonblank("kind", self.kind)
        _require_type("quantity", self.quantity, int)
        if self.quantity < 1:
            raise ValueError("quantity must be positive")


@dataclass(frozen=True)
class PriceComponent:
    dimension: Dimension
    commercial_role: CommercialRole
    amount: Value
    currency: Value
    unit: Value
    provenance: ProvenanceRecord

    def __post_init__(self) -> None:
        _require_type("dimension", self.dimension, Dimension)
        _require_type("commercial_role", self.commercial_role, CommercialRole)
        for name in ("amount", "currency", "unit"):
            _require_type(name, getattr(self, name), Value)
        _require_type("provenance", self.provenance, ProvenanceRecord)


class TimeRestrictionKind(enum.Enum):
    NO_DECLARED_RESTRICTION = "no_declared_restriction"
    BOUNDED = "bounded"
    RECURRING = "recurring"
    RESTRICTION_UNRESOLVED = "restriction_unresolved"


@dataclass(frozen=True)
class TimeRestriction:
    """One record for every member of the C.6 one-of; unused fields are None (D5)."""

    kind: TimeRestrictionKind
    start: Value | None
    end: Value | None
    raw_text: Value | None
    pointer: str | None
    reason: str | None

    def __post_init__(self) -> None:
        _require_type("kind", self.kind, TimeRestrictionKind)
        bounded = self.kind is TimeRestrictionKind.BOUNDED
        for name in ("start", "end", "raw_text"):
            value = getattr(self, name)
            if bounded:
                _require_type(name, value, Value)
            elif value is not None:
                raise ValueError(f"a {self.kind.name} restriction carries no {name}")
        if self.kind in (TimeRestrictionKind.RECURRING, TimeRestrictionKind.RESTRICTION_UNRESOLVED):
            _require_nonblank("pointer", self.pointer)
        elif self.pointer is not None:
            raise ValueError(f"a {self.kind.name} restriction carries no pointer")
        if self.kind is TimeRestrictionKind.RESTRICTION_UNRESOLVED:
            _require_nonblank("reason", self.reason)
        elif self.reason is not None:
            raise ValueError(f"a {self.kind.name} restriction carries no reason")

    @classmethod
    def none(cls) -> TimeRestriction:
        return cls(TimeRestrictionKind.NO_DECLARED_RESTRICTION, None, None, None, None, None)

    @classmethod
    def bounded(cls, start: Value, end: Value, raw_text: Value) -> TimeRestriction:
        return cls(TimeRestrictionKind.BOUNDED, start, end, raw_text, None, None)

    @classmethod
    def recurring(cls, pointer: str) -> TimeRestriction:
        return cls(TimeRestrictionKind.RECURRING, None, None, None, pointer, None)

    @classmethod
    def unresolved(cls, pointer: str, reason: str) -> TimeRestriction:
        return cls(TimeRestrictionKind.RESTRICTION_UNRESOLVED, None, None, None, pointer, reason)


@dataclass(frozen=True)
class Applicability:
    execution_mode: Value
    service_tier: Value
    pricing_variant: Value
    context_band: Value
    region: Value
    data_retention: Value
    time_restriction: TimeRestriction

    def __post_init__(self) -> None:
        for name in ("execution_mode", "service_tier", "pricing_variant", "context_band",
                     "region", "data_retention"):
            _require_type(name, getattr(self, name), Value)
        _require_type("time_restriction", self.time_restriction, TimeRestriction)

    @classmethod
    def unrepresented(cls) -> Applicability:
        return cls(not_represented(), not_represented(), not_represented(), not_represented(),
                   not_represented(), not_represented(), TimeRestriction.none())


@dataclass(frozen=True)
class PriceGroup:
    applicability: Applicability
    components: tuple[PriceComponent, ...]

    def __post_init__(self) -> None:
        _require_type("applicability", self.applicability, Applicability)
        _require_tuple_of("components", self.components, PriceComponent)


@dataclass(frozen=True)
class Condition:
    name: str
    value: Value

    def __post_init__(self) -> None:
        _require_nonblank("name", self.name)
        _require_type("value", self.value, Value)


class ProgramReferenceKind(enum.Enum):
    PROMOTION = "promotion"
    CAMPAIGN = "campaign"
    PRICE_PROGRAM = "price_program"


@dataclass(frozen=True)
class ProgramReference:
    reference: str
    kind: ProgramReferenceKind
    established_meaning: bool
    provenance: ProvenanceRecord

    def __post_init__(self) -> None:
        _require_nonblank("reference", self.reference)
        _require_type("kind", self.kind, ProgramReferenceKind)
        _require_type("established_meaning", self.established_meaning, bool)
        _require_type("provenance", self.provenance, ProvenanceRecord)


@dataclass(frozen=True)
class Eligibility:
    audience: Value
    requirements: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_type("audience", self.audience, Value)
        _require_tuple_of("requirements", self.requirements, str)


@dataclass(frozen=True)
class UsageLimit:
    metric: str
    limit: Value
    period: Value
    provenance: ProvenanceRecord

    def __post_init__(self) -> None:
        _require_nonblank("metric", self.metric)
        _require_type("limit", self.limit, Value)
        _require_type("period", self.period, Value)
        _require_type("provenance", self.provenance, ProvenanceRecord)


@dataclass(frozen=True)
class UninterpretedField:
    """A retained field kept in tagged form (D8)."""

    field_path: str
    field_class: FieldClass
    tagged_value: PreTagged

    def __post_init__(self) -> None:
        _require_nonblank("field_path", self.field_path)
        _require_type("field_class", self.field_class, FieldClass)
        _require_type("tagged_value", self.tagged_value, PreTagged)


@dataclass(frozen=True)
class OfferState:
    """Commercial content of one offer (D9). Build it with ``identity.build_offer_state``;
    the stored ``content_digest`` is checked against the stored content."""

    offer_id: str
    price_groups: tuple[PriceGroup, ...]
    conditions: tuple[Condition, ...]
    eligibility: tuple[Eligibility, ...]
    usage_limits: tuple[UsageLimit, ...]
    program_references: tuple[ProgramReference, ...]
    uninterpreted: tuple[UninterpretedField, ...]
    content_digest: str

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        hex_part = self.offer_id[len(_OFFER_ID_PREFIX):]
        if (not self.offer_id.startswith(_OFFER_ID_PREFIX) or len(hex_part) != 64
                or not set(hex_part) <= _HEX_DIGITS):
            raise ValueError("offer_id must be 'mpwo1:' followed by 64 lowercase hex digits")
        _require_tuple_of("price_groups", self.price_groups, PriceGroup)
        _require_tuple_of("conditions", self.conditions, Condition)
        _require_tuple_of("eligibility", self.eligibility, Eligibility)
        _require_tuple_of("usage_limits", self.usage_limits, UsageLimit)
        _require_tuple_of("program_references", self.program_references, ProgramReference)
        _require_tuple_of("uninterpreted", self.uninterpreted, UninterpretedField)
        from .identity import canonical_collections, content_digest

        current = (self.price_groups, self.conditions, self.eligibility, self.usage_limits,
                   self.program_references, self.uninterpreted)
        if canonical_collections(*current) != current:
            raise ValueError("offer state collections are not in canonical order")
        expected = content_digest(
            price_groups=self.price_groups, conditions=self.conditions, eligibility=self.eligibility,
            usage_limits=self.usage_limits, program_references=self.program_references,
            uninterpreted=self.uninterpreted)
        if self.content_digest != expected:
            raise ValueError("content_digest does not match the offer state's content")


# --- Gate 1b U2: applicability, freshness and status results (F.1–F.4, C.8, AM-15) ---


class ApplicabilityState(enum.Enum):
    NO_DECLARED_RESTRICTION = "no_declared_restriction"
    APPLICABLE = "applicable"
    NOT_YET_APPLICABLE = "not_yet_applicable"
    EXPIRED = "expired"
    RESTRICTION_UNRESOLVED = "restriction_unresolved"
    SCHEDULE_UNEVALUATED = "schedule_unevaluated"


class FreshnessCategory(enum.Enum):
    LIVE_FEED = "live_feed"
    CURATED_TIME_BOUND = "curated_time_bound"
    FREE_TIER_LIMITS = "free_tier_limits"
    CURATED_STABLE = "curated_stable"


class FreshnessBasisKind(enum.Enum):
    OBSERVED = "observed"
    VERIFIED = "verified"


class CapSource(enum.Enum):
    LIMIT = "limit"
    PUBLISHED_EXPIRY = "published_expiry"
    PUBLISHED_CHANGE_DATE = "published_change_date"


class FreshnessState(enum.Enum):
    FRESH = "fresh"
    STALE = "stale"
    UNVERIFIABLE = "unverifiable"


@dataclass(frozen=True)
class FreshnessAssessment:
    """C.8: deadline and cap_source are None exactly when the state is UNVERIFIABLE."""

    category: FreshnessCategory
    basis_kind: FreshnessBasisKind
    basis_time: Value
    deadline: datetime | None
    cap_source: CapSource | None
    state: FreshnessState

    def __post_init__(self) -> None:
        _require_type("category", self.category, FreshnessCategory)
        _require_type("basis_kind", self.basis_kind, FreshnessBasisKind)
        _require_type("basis_time", self.basis_time, Value)
        _require_type("state", self.state, FreshnessState)
        if self.state is FreshnessState.UNVERIFIABLE:
            if self.deadline is not None or self.cap_source is not None:
                raise ValueError("an UNVERIFIABLE assessment carries no deadline or cap_source")
            return
        if type(self.deadline) is not datetime or self.deadline.tzinfo is None \
                or self.deadline.utcoffset() is None:
            raise ValueError("deadline must be a timezone-aware datetime")
        _require_type("cap_source", self.cap_source, CapSource)


class Presence(enum.Enum):
    """AM-15 §5: whether the offer is in the latest snapshot. U3 decides it."""

    PRESENT = "present"
    ABSENT_FROM_LATEST = "absent_from_latest"
    LATEST_ROW_INCONSISTENT = "latest_row_inconsistent"
    LATEST_SNAPSHOT_INCONSISTENT = "latest_snapshot_inconsistent"
    LATEST_SNAPSHOT_UNSUPPORTED = "latest_snapshot_unsupported"
    LATEST_EVIDENCE_ONLY = "latest_evidence_only"


class NotCurrentReason(enum.Enum):
    """AM-15 §6 reasons; declaration order is the summary priority."""

    LATEST_SNAPSHOT_UNSUPPORTED = "latest_snapshot_unsupported"
    LATEST_SNAPSHOT_INCONSISTENT = "latest_snapshot_inconsistent"
    LATEST_ROW_INCONSISTENT = "latest_row_inconsistent"
    LATEST_EVIDENCE_ONLY = "latest_evidence_only"
    ABSENT_FROM_LATEST = "absent_from_latest"
    UNVERIFIABLE = "unverifiable"
    STALE = "stale"
    RESTRICTION_UNRESOLVED = "restriction_unresolved"
    EXPIRED = "expired"
    NOT_YET_APPLICABLE = "not_yet_applicable"
    SCHEDULE_UNEVALUATED = "schedule_unevaluated"


_REASON_PRIORITY = {reason: index for index, reason in enumerate(NotCurrentReason)}


@dataclass(frozen=True)
class CurrentStatus:
    """AM-15 §6 summary: ``all_reasons`` is in priority order without repeats and
    ``primary_reason`` is its first element; a current status has neither."""

    current: bool
    primary_reason: NotCurrentReason | None
    all_reasons: tuple[NotCurrentReason, ...]

    def __post_init__(self) -> None:
        _require_type("current", self.current, bool)
        _require_tuple_of("all_reasons", self.all_reasons, NotCurrentReason)
        if self.current:
            if self.primary_reason is not None or self.all_reasons:
                raise ValueError("a current status carries no reasons")
            return
        if not self.all_reasons:
            raise ValueError("a not-current status needs at least one reason")
        ranks = [_REASON_PRIORITY[reason] for reason in self.all_reasons]
        if any(later <= earlier for earlier, later in zip(ranks, ranks[1:])):
            raise ValueError("all_reasons must be in priority order without repeats")
        _require_type("primary_reason", self.primary_reason, NotCurrentReason)
        if self.primary_reason is not self.all_reasons[0]:
            raise ValueError("primary_reason must be the first of all_reasons")


class UnsupportedSourceReason(enum.Enum):
    """AM-14 §1: why no binding recognized a snapshot; declaration order is the check order."""

    UNKNOWN_PROVIDER = "unknown_provider"
    LOCATION_MISMATCH = "location_mismatch"
    KEY_SET_MISMATCH = "key_set_mismatch"
    CONTRACT_VALUE_MISMATCH = "contract_value_mismatch"


class SnapshotInconsistencyReason(enum.Enum):
    """AM-14 §2: why a recognized snapshot's variable metadata is inconsistent."""

    TOTAL_COUNT_INVALID = "total_count_invalid"
    TOTAL_COUNT_MISMATCH = "total_count_mismatch"

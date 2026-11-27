"""Offer domain records for Gate 1b (Revision 2 §C.3–C.15, as amended).

Identity strings are exact: nothing is normalized, case-folded, stripped or
parsed.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .canonical import PreTagged
from .values import EvidenceRef, FieldClass, PolicyRef, ProvenanceRecord, Value, not_represented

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


# --- Gate 1b U3c: interpretation and history records (C.7, C.14, AM-14 §3–§4, AM-15 §5) ---


def _require_optional_type(name: str, value: object, kind: type) -> None:
    if value is not None and type(value) is not kind:
        raise TypeError(f"{name} must be {kind.__name__} or None")


def _require_int(name: str, value: object) -> None:
    if type(value) is not int:
        raise TypeError(f"{name} must be int")


def _require_aware_time(name: str, value: object) -> None:
    if type(value) is not datetime:
        raise TypeError(f"{name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


class ObservationOutcome(enum.Enum):
    INTERPRETED = "interpreted"
    PARTIAL = "partial"
    EVIDENCE_ONLY = "evidence_only"
    ROW_INCONSISTENT = "row_inconsistent"
    SUPPRESSED_BY_SNAPSHOT = "suppressed_by_snapshot"


_EMITTING_OUTCOMES = frozenset({ObservationOutcome.INTERPRETED, ObservationOutcome.PARTIAL})


@dataclass(frozen=True)
class EmittedOffer:
    """One offer a row emits: its key, its state and the display name seen with it."""

    key: OfferKey
    state: OfferState
    display_name: Value

    def __post_init__(self) -> None:
        _require_type("key", self.key, OfferKey)
        _require_type("state", self.state, OfferState)
        _require_type("display_name", self.display_name, Value)
        from .identity import offer_id

        if self.state.offer_id != offer_id(self.key):
            raise ValueError("the emitted state does not belong to the emitted key")


@dataclass(frozen=True)
class NormalizedObservation:
    """C.14: what one row became. ``evidence`` refers to the whole row (R3)."""

    evidence: EvidenceRef
    policy: PolicyRef | None
    outcome: ObservationOutcome
    reason: str | None
    emitted: tuple[EmittedOffer, ...]

    def __post_init__(self) -> None:
        _require_type("evidence", self.evidence, EvidenceRef)
        _require_optional_type("policy", self.policy, PolicyRef)
        _require_type("outcome", self.outcome, ObservationOutcome)
        _require_tuple_of("emitted", self.emitted, EmittedOffer)
        emitting = self.outcome in _EMITTING_OUTCOMES
        if emitting:
            if self.reason is not None:
                raise ValueError(f"a {self.outcome.name} observation carries no reason")
        else:
            _require_nonblank("reason", self.reason)
        if self.evidence.field_path != "$":
            raise ValueError("an observation's evidence refers to the whole row ('$')")
        if self.policy is None and self.outcome is not ObservationOutcome.SUPPRESSED_BY_SNAPSHOT:
            raise ValueError("only a SUPPRESSED_BY_SNAPSHOT observation may lack a policy")
        if emitting and not self.emitted:
            raise ValueError(f"a {self.outcome.name} observation emits at least one offer")
        if not emitting and self.emitted:
            raise ValueError(f"a {self.outcome.name} observation emits no offer")
        ids = [item.state.offer_id for item in self.emitted]
        if len(set(ids)) != len(ids):
            raise ValueError("emitted offer_ids must be distinct")
        for item in self.emitted:
            if item.key.exact_provider_catalog_id != self.evidence.offering_id:
                raise ValueError("an emitted offer's catalog id must be its row's offering_id (R5)")


class SnapshotOutcome(enum.Enum):
    INTERPRETED = "interpreted"
    PARTIALLY_INTERPRETED = "partially_interpreted"
    EVIDENCE_ONLY = "evidence_only"
    UNSUPPORTED_SOURCE = "unsupported_source"
    SNAPSHOT_INCONSISTENT = "snapshot_inconsistent"


@dataclass(frozen=True)
class SnapshotInterpretation:
    """C.14: what one snapshot became, with its rows in ``offering_id`` order."""

    snapshot_id: int
    policy: PolicyRef | None
    outcome: SnapshotOutcome
    unsupported_reason: UnsupportedSourceReason | None
    inconsistency_reason: SnapshotInconsistencyReason | None
    observations: tuple[NormalizedObservation, ...]

    def __post_init__(self) -> None:
        _require_int("snapshot_id", self.snapshot_id)
        _require_optional_type("policy", self.policy, PolicyRef)
        _require_type("outcome", self.outcome, SnapshotOutcome)
        _require_optional_type("unsupported_reason", self.unsupported_reason, UnsupportedSourceReason)
        _require_optional_type("inconsistency_reason", self.inconsistency_reason, SnapshotInconsistencyReason)
        _require_tuple_of("observations", self.observations, NormalizedObservation)
        outcome = self.outcome
        shape = (self.policy is not None, self.unsupported_reason is not None, self.inconsistency_reason is not None)
        expected = {SnapshotOutcome.UNSUPPORTED_SOURCE: (False, True, False),
                    SnapshotOutcome.SNAPSHOT_INCONSISTENT: (True, False, True)}.get(outcome, (True, False, False))
        if shape != expected:
            raise ValueError(f"inconsistent {outcome.name} snapshot interpretation")
        ids = [o.evidence.offering_id for o in self.observations]
        if any(later <= earlier for earlier, later in zip(ids, ids[1:])):
            raise ValueError("observations must be in strictly increasing offering_id order")
        for observation in self.observations:
            if observation.evidence.snapshot_id != self.snapshot_id:
                raise ValueError("an observation belongs to another snapshot")
            if observation.policy != self.policy:
                raise ValueError("an observation names another policy")
        outcomes = [o.outcome for o in self.observations]
        suppressed = ObservationOutcome.SUPPRESSED_BY_SNAPSHOT
        if outcome in (SnapshotOutcome.UNSUPPORTED_SOURCE, SnapshotOutcome.SNAPSHOT_INCONSISTENT):
            reason = (self.unsupported_reason or self.inconsistency_reason).name
            if any(o.outcome is not suppressed or o.reason != reason for o in self.observations):
                raise ValueError(f"every row of a {outcome.name} snapshot is suppressed with its reason")
        elif outcome is SnapshotOutcome.EVIDENCE_ONLY:
            if any(item is not ObservationOutcome.EVIDENCE_ONLY for item in outcomes):
                raise ValueError("every row of an EVIDENCE_ONLY snapshot is EVIDENCE_ONLY")
        else:
            if suppressed in outcomes:
                raise ValueError(f"no row of a {outcome.name} snapshot is suppressed")
            defective = ObservationOutcome.ROW_INCONSISTENT in outcomes
            if defective != (outcome is SnapshotOutcome.PARTIALLY_INTERPRETED):
                raise ValueError("a snapshot is PARTIALLY_INTERPRETED exactly when a row is ROW_INCONSISTENT")

    @property
    def affected(self) -> tuple[tuple[EvidenceRef, str], ...]:
        """The affected refs and reasons: each ROW_INCONSISTENT row, in order."""
        return tuple((o.evidence, o.reason) for o in self.observations
                     if o.outcome is ObservationOutcome.ROW_INCONSISTENT)


class CloseReason(enum.Enum):
    OPEN = "open"
    CONTENT_CHANGED = "content_changed"
    ABSENT = "absent"
    TIME_ORDER_RESET = "time_order_reset"
    UNINTERPRETABLE = "uninterpretable"


@dataclass(frozen=True)
class StateOccurrence:
    """C.7: one run of one state of one offer, with every supporting observation."""

    offer_id: str
    occurrence_index: int
    state: OfferState
    content_digest: str
    first_snapshot_id: int
    first_observed_at: datetime
    last_snapshot_id: int
    last_observed_at: datetime
    presence_episode: int
    close_reason: CloseReason
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_type("state", self.state, OfferState)
        _require_type("content_digest", self.content_digest, str)
        _require_int("first_snapshot_id", self.first_snapshot_id)
        _require_int("last_snapshot_id", self.last_snapshot_id)
        _require_int("presence_episode", self.presence_episode)
        _require_type("close_reason", self.close_reason, CloseReason)
        _require_tuple_of("evidence", self.evidence, EvidenceRef)
        _require_aware_time("first_observed_at", self.first_observed_at)
        _require_aware_time("last_observed_at", self.last_observed_at)
        if self.offer_id != self.state.offer_id or self.content_digest != self.state.content_digest:
            raise ValueError("offer_id and content_digest must be those of the state")
        if self.occurrence_index < 0:
            raise ValueError("occurrence_index must be >= 0")
        if not 0 <= self.presence_episode <= self.occurrence_index:
            raise ValueError("presence_episode must be between 0 and occurrence_index")
        if not self.evidence:
            raise ValueError("an occurrence needs at least one supporting observation")
        row = (self.evidence[0].snapshot_provider, self.evidence[0].offering_id)
        for ref in self.evidence:
            if ref.field_path != "$":
                raise ValueError("an occurrence's evidence refers to whole rows ('$')")
            if (ref.snapshot_provider, ref.offering_id) != row:
                raise ValueError("an occurrence's evidence comes from one row of one provider")
        snapshot_ids = [ref.snapshot_id for ref in self.evidence]
        if len(set(snapshot_ids)) != len(snapshot_ids):
            raise ValueError("an occurrence's snapshots do not repeat")
        times = [ref.observed_at for ref in self.evidence]
        if any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ValueError("an occurrence's observed_at strictly increases")
        first, last = self.evidence[0], self.evidence[-1]
        if (self.first_snapshot_id, self.first_observed_at) != (first.snapshot_id, first.observed_at) \
                or (self.last_snapshot_id, self.last_observed_at) != (last.snapshot_id, last.observed_at):
            raise ValueError("first_* and last_* must be those of the first and last evidence ref")


_SAME_EPISODE = frozenset({CloseReason.CONTENT_CHANGED, CloseReason.TIME_ORDER_RESET})


@dataclass(frozen=True)
class Offer:
    """C.7 as amended (R2): the offer's occurrences and its presence in the latest snapshot."""

    offer_key: OfferKey
    offer_id: str
    model_ref: ModelRef
    occurrences: tuple[StateOccurrence, ...]
    presence: Presence

    def __post_init__(self) -> None:
        _require_type("offer_key", self.offer_key, OfferKey)
        _require_type("offer_id", self.offer_id, str)
        _require_type("model_ref", self.model_ref, ModelRef)
        _require_tuple_of("occurrences", self.occurrences, StateOccurrence)
        _require_type("presence", self.presence, Presence)
        from .identity import offer_id

        key, model = self.offer_key, self.model_ref
        if self.offer_id != offer_id(key):
            raise ValueError("offer_id does not match offer_key")
        if (model.seller_id, model.commercial_channel_id, model.exact_provider_catalog_id) != \
                (key.seller_id, key.commercial_channel_id, key.exact_provider_catalog_id):
            raise ValueError("model_ref must name the key's seller, channel and catalog id")
        if not self.occurrences:
            raise ValueError("an offer has at least one occurrence")
        for index, item in enumerate(self.occurrences):
            if item.offer_id != self.offer_id:
                raise ValueError("an occurrence belongs to another offer")
            if item.occurrence_index != index:
                raise ValueError("occurrences are indexed 0, 1, 2… in order")
        if self.occurrences[0].presence_episode != 0:
            raise ValueError("the first occurrence is in presence episode 0")
        for earlier, later in zip(self.occurrences, self.occurrences[1:]):
            if earlier.close_reason is CloseReason.OPEN:
                raise ValueError("only the last occurrence may be OPEN")
            step = 0 if earlier.close_reason in _SAME_EPISODE else 1
            if later.presence_episode != earlier.presence_episode + step:
                raise ValueError(f"wrong presence episode after {earlier.close_reason.name}")
            if earlier.close_reason is CloseReason.CONTENT_CHANGED \
                    and later.content_digest == earlier.content_digest:
                raise ValueError("a CONTENT_CHANGED occurrence is followed by different content")
        last = self.occurrences[-1]
        if last.close_reason in _SAME_EPISODE:
            raise ValueError(f"the last occurrence cannot be closed {last.close_reason.name}")
        if (last.close_reason is CloseReason.OPEN) != (self.presence is Presence.PRESENT):
            raise ValueError("the last occurrence is OPEN exactly when the offer is PRESENT")

    @property
    def last_known_occurrence(self) -> StateOccurrence:
        return self.occurrences[-1]


# --- Gate 1b U3d: an offer's facts at ``now`` (F.3, F.4, AM-15 §5–§6) ---


@dataclass(frozen=True)
class OfferEvaluation:
    """The separate facts about one offer at ``now`` and their summary. A PRESENT offer has a
    freshness assessment and one state per price group; any other offer has neither (T3)."""

    offer_id: str
    presence: Presence
    freshness: FreshnessAssessment | None
    group_states: tuple[ApplicabilityState, ...]
    status: CurrentStatus

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_type("presence", self.presence, Presence)
        _require_optional_type("freshness", self.freshness, FreshnessAssessment)
        _require_tuple_of("group_states", self.group_states, ApplicabilityState)
        _require_type("status", self.status, CurrentStatus)
        from .temporal import summarize_status

        if self.presence is Presence.PRESENT:
            if self.freshness is None or not self.group_states:
                raise ValueError("a PRESENT offer has a freshness assessment and at least one group state")
        elif self.freshness is not None or self.group_states:
            raise ValueError("an offer that is not PRESENT has no freshness assessment and no group states")
        freshness = None if self.freshness is None else self.freshness.state
        if self.status != summarize_status(self.presence, freshness, self.group_states):
            raise ValueError("status must summarize presence, freshness and group states")


# --- Gate 1b U5: observed price changes (C.12, E.8; AM-12 §3) ---

OBSERVED_PRICE_CHANGE_LABEL = "observed price change"


class ChangeDirection(enum.Enum):
    UNCHANGED = "unchanged"
    DECREASE = "decrease"
    INCREASE = "increase"
    UNKNOWN = "unknown"


class ChangeAggregate(enum.Enum):
    UNCHANGED = "unchanged"
    DECREASE = "decrease"
    INCREASE = "increase"
    MIXED = "mixed"
    PARTIAL = "partial"
    NONCOMPARABLE = "noncomparable"


class PercentageStatus(enum.Enum):
    EXACT = "exact"
    ROUNDED = "rounded"
    UNKNOWN_PRICE = "unknown_price"
    ZERO_BASE = "zero_base"
    NUMERIC_RANGE = "numeric_range"


class LegacyClearReason(enum.Enum):
    """What ended a legacy decrease event: a legacy reset reason, a legacy aggregate, or a newer
    decrease that replaced it (``DECREASE``)."""

    ABSENCE = "absence"
    BASIS_CHANGED = "basis_changed"
    QUOTE_UNSUPPORTED = "quote_unsupported"
    TIME_ORDER_RESET = "time_order_reset"
    UNKNOWN_COMPONENT = "unknown_component"
    INCREASE = "increase"
    MIXED = "mixed"
    DECREASE = "decrease"


def aggregate_direction(directions: tuple[ChangeDirection, ...]) -> ChangeAggregate:
    """The accepted aggregate of component directions, for any number of components."""
    _require_tuple_of("directions", directions, ChangeDirection)
    if not directions:
        raise ValueError("directions must not be empty")
    unknown = directions.count(ChangeDirection.UNKNOWN)
    if unknown:
        return ChangeAggregate.NONCOMPARABLE if unknown == len(directions) else ChangeAggregate.PARTIAL
    if ChangeDirection.DECREASE in directions and ChangeDirection.INCREASE in directions:
        return ChangeAggregate.MIXED
    if ChangeDirection.DECREASE in directions:
        return ChangeAggregate.DECREASE
    if ChangeDirection.INCREASE in directions:
        return ChangeAggregate.INCREASE
    return ChangeAggregate.UNCHANGED


def _require_optional_finite_decimal(name: str, value: object) -> None:
    if value is not None and (type(value) is not Decimal or not value.is_finite()):
        raise TypeError(f"{name} must be a finite Decimal or None")


@dataclass(frozen=True)
class DimensionChange:
    dimension: Dimension
    previous: Decimal | None
    current: Decimal | None
    direction: ChangeDirection
    percentage: Decimal | None
    percentage_status: PercentageStatus

    def __post_init__(self) -> None:
        _require_type("dimension", self.dimension, Dimension)
        _require_optional_finite_decimal("previous", self.previous)
        _require_optional_finite_decimal("current", self.current)
        _require_type("direction", self.direction, ChangeDirection)
        _require_optional_finite_decimal("percentage", self.percentage)
        _require_type("percentage_status", self.percentage_status, PercentageStatus)
        if (self.direction is ChangeDirection.UNKNOWN) != (self.previous is None or self.current is None):
            raise ValueError("the direction is UNKNOWN exactly when an amount is missing")


@dataclass(frozen=True)
class LegacyEvent:
    active_through_snapshot_id: int
    cleared_by: LegacyClearReason | None

    def __post_init__(self) -> None:
        _require_int("active_through_snapshot_id", self.active_through_snapshot_id)
        _require_optional_type("cleared_by", self.cleared_by, LegacyClearReason)


@dataclass(frozen=True)
class ObservedPriceChange:
    """A price change between two adjacent occurrences of one offer, in one presence episode."""

    offer_id: str
    from_occurrence: int
    to_occurrence: int
    from_snapshot_id: int
    to_snapshot_id: int
    observed_at: datetime
    dimension_changes: tuple[DimensionChange, ...]
    aggregate: ChangeAggregate
    context_changed: bool
    legacy: LegacyEvent | None

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        for name in ("from_occurrence", "to_occurrence", "from_snapshot_id", "to_snapshot_id"):
            _require_int(name, getattr(self, name))
        if type(self.observed_at) is not datetime:
            raise TypeError("observed_at must be a datetime")
        _require_tuple_of("dimension_changes", self.dimension_changes, DimensionChange)
        _require_type("aggregate", self.aggregate, ChangeAggregate)
        _require_type("context_changed", self.context_changed, bool)
        _require_optional_type("legacy", self.legacy, LegacyEvent)
        _require_aware_time("observed_at", self.observed_at)
        if self.from_occurrence < 0 or self.to_occurrence != self.from_occurrence + 1:
            raise ValueError("a change joins an occurrence to the next one")
        if self.from_snapshot_id == self.to_snapshot_id:
            raise ValueError("a change joins two different snapshots")
        if not self.dimension_changes:
            raise ValueError("a change has at least one dimension change")
        dimensions = [item.dimension for item in self.dimension_changes]
        if len(set(dimensions)) != len(dimensions):
            raise ValueError("a dimension is named twice")
        if self.aggregate is not aggregate_direction(tuple(item.direction for item in self.dimension_changes)):
            raise ValueError("aggregate must be the aggregate of the component directions")

    @property
    def label(self) -> str:
        return OBSERVED_PRICE_CHANGE_LABEL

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
    """A price change between two adjacent occurrences of one offer, in one presence episode.

    ``from_group`` and ``to_group`` index the price group the change is about in the earlier and in the
    later occurrence's state, in stored order; None means the group has no counterpart in that state,
    and such a change is never comparable, always has a changed context and never comes from the legacy
    projection."""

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
    from_group: int | None
    to_group: int | None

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
        _require_optional_type("from_group", self.from_group, int)
        _require_optional_type("to_group", self.to_group, int)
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
        if self.from_group is None and self.to_group is None:
            raise ValueError("a change is about a price group of at least one of the two states")
        if any(group is not None and group < 0 for group in (self.from_group, self.to_group)):
            raise ValueError("from_group and to_group must be >= 0")
        if self.from_group is None and any(item.previous is not None for item in self.dimension_changes):
            raise ValueError("a change with no earlier group has no previous amount")
        if self.to_group is None and any(item.current is not None for item in self.dimension_changes):
            raise ValueError("a change with no later group has no current amount")
        if None in (self.from_group, self.to_group):
            if not self.context_changed:
                raise ValueError("a group with no counterpart always changes the context")
            if self.legacy is not None:
                raise ValueError("a group with no counterpart is never a legacy event")

    @property
    def label(self) -> str:
        return OBSERVED_PRICE_CHANGE_LABEL


# --- Gate 1b U6a: component comparison and savings qualification (C.10, C.11, E.2–E.5; AM-10) ---

EXECUTION_MODE_BATCH = "batch"
EXECUTION_MODE_REALTIME = "realtime"
SERVICE_TIER_STANDARD = "standard"
ASSUMPTION_OTHER_CHARGES_UNRESOLVED = "other_charges_unresolved"


class ComparisonStatus(enum.Enum):
    """§E.2 statuses, in precedence order."""

    NON_COMPARABLE = "non_comparable"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    CONDITIONALLY_COMPARABLE = "conditionally_comparable"
    DIRECTLY_COMPARABLE = "directly_comparable"


class ComparisonReason(enum.Enum):
    """Why two components cannot be compared; declaration order is the report order. A reason
    does not say which side raised it."""

    DIMENSION_MISMATCH = "dimension_mismatch"
    CURRENCY_MISMATCH = "currency_mismatch"
    UNIT_KIND_MISMATCH = "unit_kind_mismatch"
    MODEL_EQUIVALENCE_UNRESOLVED = "model_equivalence_unresolved"
    VALUE_MISSING = "value_missing"
    VALUE_NULL = "value_null"
    VALUE_MALFORMED = "value_malformed"
    VALUE_UNSUPPORTED = "value_unsupported"
    VALUE_UNINTERPRETED = "value_uninterpreted"
    VALUE_UNKNOWN = "value_unknown"
    VALUE_NOT_REPRESENTED = "value_not_represented"
    VALUE_NOT_PUBLISHED = "value_not_published"
    VALUE_UNAVAILABLE = "value_unavailable"
    VALUE_NOT_APPLICABLE = "value_not_applicable"
    CURRENCY_UNKNOWN = "currency_unknown"
    UNIT_UNKNOWN = "unit_unknown"
    UNIT_SCALING_OUT_OF_RANGE = "unit_scaling_out_of_range"
    REFERENCE_CLAIM_ROLE = "reference_claim_role"
    NOT_CURRENT = "not_current"
    STALE = "stale"
    UNVERIFIABLE = "unverifiable"
    NOT_APPLICABLE_NOW = "not_applicable_now"
    RESTRICTION_UNRESOLVED = "restriction_unresolved"
    SCHEDULE_EVALUATION_DEFERRED = "schedule_evaluation_deferred"
    TERMS_UNRESOLVED = "terms_unresolved"
    APPLICABILITY_UNRESOLVED = "applicability_unresolved"
    CONTEXT_UNRESOLVED = "context_unresolved"


class ComparisonCondition(enum.Enum):
    """A known, stated difference between the two sides. A condition never hides an unknown."""

    EXECUTION_MODE_DIFFERS = "execution_mode_differs"
    SERVICE_TIER_DIFFERS = "service_tier_differs"
    PRICING_VARIANT_DIFFERS = "pricing_variant_differs"
    CONTEXT_BAND_DIFFERS = "context_band_differs"
    REGION_DIFFERS = "region_differs"
    DATA_RETENTION_DIFFERS = "data_retention_differs"
    TIME_WINDOW_DIFFERS = "time_window_differs"
    ROLE_DIFFERS = "role_differs"
    CONDITIONS_DIFFER = "conditions_differ"
    ELIGIBILITY_DIFFERS = "eligibility_differs"
    USAGE_LIMITS_DIFFER = "usage_limits_differ"
    PROGRAM_REFERENCES_DIFFER = "program_references_differ"


class ComparisonDirection(enum.Enum):
    """How the left amount stands against the right one."""

    LOWER = "lower"
    EQUAL = "equal"
    HIGHER = "higher"


_HARD_REASONS = frozenset({ComparisonReason.DIMENSION_MISMATCH, ComparisonReason.CURRENCY_MISMATCH,
                           ComparisonReason.UNIT_KIND_MISMATCH})
_COMPARABLE = frozenset({ComparisonStatus.CONDITIONALLY_COMPARABLE, ComparisonStatus.DIRECTLY_COMPARABLE})


def _require_declaration_order(name: str, items: tuple, kind: type[enum.Enum]) -> None:
    ranks = [list(kind).index(item) for item in items]
    if any(later <= earlier for earlier, later in zip(ranks, ranks[1:])):
        raise ValueError(f"{name} must be in declaration order without repeats")


def comparison_status(reasons: tuple[ComparisonReason, ...],
                      conditions: tuple[ComparisonCondition, ...]) -> ComparisonStatus:
    """§E.2: a hard incompatibility, then any reason, then any condition."""
    _require_tuple_of("reasons", reasons, ComparisonReason)
    _require_tuple_of("conditions", conditions, ComparisonCondition)
    if any(reason in _HARD_REASONS for reason in reasons):
        return ComparisonStatus.NON_COMPARABLE
    if reasons:
        return ComparisonStatus.INSUFFICIENT_EVIDENCE
    if conditions:
        return ComparisonStatus.CONDITIONALLY_COMPARABLE
    return ComparisonStatus.DIRECTLY_COMPARABLE


@dataclass(frozen=True)
class GroupRef:
    """One price group of one occurrence of one offer."""

    offer_id: str
    occurrence_index: int
    group_index: int

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_int("group_index", self.group_index)
        if self.occurrence_index < 0 or self.group_index < 0:
            raise ValueError("occurrence_index and group_index must be >= 0")


@dataclass(frozen=True)
class ComponentRef:
    """A named component of a group; the group need not hold it."""

    group: GroupRef
    dimension: Dimension
    role: CommercialRole

    def __post_init__(self) -> None:
        _require_type("group", self.group, GroupRef)
        _require_type("dimension", self.dimension, Dimension)
        _require_type("role", self.role, CommercialRole)


@dataclass(frozen=True)
class ComponentComparison:
    """C.11: the comparison of two named components at ``evaluated_at``.

    Orientation: ``delta`` is the right amount minus the left amount, and ``percentage`` is
    the right-to-left change relative to the right amount, so a positive ``delta`` and a
    positive ``percentage`` both mean the left side is lower. ``delta`` is exact or absent.
    Direction, delta and percentage are given only when the status is comparable.
    """

    left: ComponentRef
    right: ComponentRef
    status: ComparisonStatus
    reasons: tuple[ComparisonReason, ...]
    conditions: tuple[ComparisonCondition, ...]
    assumptions: tuple[str, ...]
    direction: ComparisonDirection | None
    delta: Decimal | None
    percentage: Decimal | None
    percentage_status: PercentageStatus | None
    evaluated_at: datetime

    def __post_init__(self) -> None:
        _require_type("left", self.left, ComponentRef)
        _require_type("right", self.right, ComponentRef)
        _require_type("status", self.status, ComparisonStatus)
        _require_tuple_of("reasons", self.reasons, ComparisonReason)
        _require_tuple_of("conditions", self.conditions, ComparisonCondition)
        _require_tuple_of("assumptions", self.assumptions, str)
        _require_optional_type("direction", self.direction, ComparisonDirection)
        _require_optional_finite_decimal("delta", self.delta)
        _require_optional_finite_decimal("percentage", self.percentage)
        _require_optional_type("percentage_status", self.percentage_status, PercentageStatus)
        _require_aware_time("evaluated_at", self.evaluated_at)
        _require_declaration_order("reasons", self.reasons, ComparisonReason)
        _require_declaration_order("conditions", self.conditions, ComparisonCondition)
        if self.assumptions not in ((), (ASSUMPTION_OTHER_CHARGES_UNRESOLVED,)):
            raise ValueError(f"assumptions must be () or ({ASSUMPTION_OTHER_CHARGES_UNRESOLVED!r},)")
        if self.status is not comparison_status(self.reasons, self.conditions):
            raise ValueError("status must be the comparison status of the reasons and conditions")
        numbers = (self.direction, self.delta, self.percentage, self.percentage_status)
        if self.status not in _COMPARABLE:
            if any(item is not None for item in numbers):
                raise ValueError(f"a {self.status.name} comparison carries no direction, delta or percentage")
            return
        if self.direction is None or self.percentage_status is None:
            raise ValueError("a comparable result has a direction and a percentage status")
        if self.percentage_status is PercentageStatus.UNKNOWN_PRICE:
            raise ValueError("a comparable result has no UNKNOWN_PRICE percentage status")
        exact = self.percentage_status in (PercentageStatus.EXACT, PercentageStatus.ROUNDED)
        if (self.percentage is not None) != exact:
            raise ValueError("a percentage is present exactly when its status is EXACT or ROUNDED")
        if self.delta is not None:
            sign_ok = {ComparisonDirection.LOWER: self.delta > 0, ComparisonDirection.EQUAL: self.delta == 0,
                       ComparisonDirection.HIGHER: self.delta < 0}[self.direction]
            if not sign_ok:
                raise ValueError(f"delta has the wrong sign for direction {self.direction.name}")


class SavingsQualifier(enum.Enum):
    DISCOUNT_SAVINGS = "discount_savings"
    PROMOTION_SAVINGS = "promotion_savings"
    BATCH_SAVINGS = "batch_savings"
    SERVICE_TIER_SAVINGS = "service_tier_savings"
    TIME_WINDOW_SAVINGS = "time_window_savings"


class SavingsOutcome(enum.Enum):
    """§E.3 outcomes, in precedence order."""

    NON_COMPARABLE = "non_comparable"
    NOT_QUALIFIED = "not_qualified"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    QUALIFIED_WITH_CONDITIONS = "qualified_with_conditions"
    QUALIFIED = "qualified"


class SavingsReason(enum.Enum):
    """The first two explain a NOT_QUALIFIED; each of the others blocks a positive outcome."""

    KNOWN_HIGHER_COMPONENT = "known_higher_component"
    NO_LOWER_COMPONENT = "no_lower_component"
    QUALIFIER_SUBJECT_UNESTABLISHED = "qualifier_subject_unestablished"
    COUNTERPART_APPLICABILITY_UNRESOLVED = "counterpart_applicability_unresolved"
    PROMOTION_UNESTABLISHED = "promotion_unestablished"
    OFFER_WIDE_CHARGE_UNRESOLVED = "offer_wide_charge_unresolved"
    OTHER_CHARGES_UNRESOLVED = "other_charges_unresolved"
    UNSUPPORTED_SCENARIO = "unsupported_scenario"


DEFINING_DIFFERENCE = {
    SavingsQualifier.DISCOUNT_SAVINGS: ComparisonCondition.ROLE_DIFFERS,
    SavingsQualifier.PROMOTION_SAVINGS: ComparisonCondition.ROLE_DIFFERS,
    SavingsQualifier.BATCH_SAVINGS: ComparisonCondition.EXECUTION_MODE_DIFFERS,
    SavingsQualifier.SERVICE_TIER_SAVINGS: ComparisonCondition.SERVICE_TIER_DIFFERS,
    SavingsQualifier.TIME_WINDOW_SAVINGS: ComparisonCondition.TIME_WINDOW_DIFFERS,
}

_EXPLAINING_REASONS = frozenset({SavingsReason.KNOWN_HIGHER_COMPONENT, SavingsReason.NO_LOWER_COMPONENT})


def _decided_before_lower(component_results: tuple[ComponentComparison, ...],
                          reasons: tuple[SavingsReason, ...]) -> bool:
    """Whether steps (a) to (c) of AM-10 §4 decide the outcome."""
    statuses = {item.status for item in component_results}
    return (ComparisonStatus.NON_COMPARABLE in statuses
            or any(item.direction is ComparisonDirection.HIGHER for item in component_results)
            or ComparisonStatus.INSUFFICIENT_EVIDENCE in statuses
            or any(reason not in _EXPLAINING_REASONS for reason in reasons))


def savings_outcome(component_results: tuple[ComponentComparison, ...], reasons: tuple[SavingsReason, ...],
                    conditions: tuple[ComparisonCondition, ...]) -> SavingsOutcome:
    """The AM-10 §4 decision procedure, steps (a) to (f) in order. Only a comparable result has a
    direction, so only a validly comparable component can disqualify (step b)."""
    _require_tuple_of("component_results", component_results, ComponentComparison)
    _require_tuple_of("reasons", reasons, SavingsReason)
    _require_tuple_of("conditions", conditions, ComparisonCondition)
    if not component_results:
        raise ValueError("component_results must not be empty")
    if any(item.status is ComparisonStatus.NON_COMPARABLE for item in component_results):
        return SavingsOutcome.NON_COMPARABLE                                            # (a)
    if any(item.direction is ComparisonDirection.HIGHER for item in component_results):
        return SavingsOutcome.NOT_QUALIFIED                                             # (b)
    if any(item.status is ComparisonStatus.INSUFFICIENT_EVIDENCE for item in component_results) \
            or any(reason not in _EXPLAINING_REASONS for reason in reasons):
        return SavingsOutcome.INSUFFICIENT_EVIDENCE                                     # (c)
    if not any(item.direction is ComparisonDirection.LOWER for item in component_results):
        return SavingsOutcome.NOT_QUALIFIED                                             # (d)
    if conditions:
        return SavingsOutcome.QUALIFIED_WITH_CONDITIONS                                 # (e)
    return SavingsOutcome.QUALIFIED                                                     # (f)


@dataclass(frozen=True)
class SavingsQualification:
    """C.10: whether ``candidate`` qualifies as a saving against ``reference`` under ``qualifier``.

    AM-10 §5: NOT_QUALIFIED means only that componentwise dominance fails; it never says the
    candidate costs more overall. ``conditions`` are the component results' conditions without
    the qualifier's defining difference.
    """

    qualifier: SavingsQualifier
    candidate: GroupRef
    reference: GroupRef
    scope: tuple[Dimension, ...]
    component_results: tuple[ComponentComparison, ...]
    outcome: SavingsOutcome
    conditions: tuple[ComparisonCondition, ...]
    reasons: tuple[SavingsReason, ...]
    evaluated_at: datetime

    def __post_init__(self) -> None:
        _require_type("qualifier", self.qualifier, SavingsQualifier)
        _require_type("candidate", self.candidate, GroupRef)
        _require_type("reference", self.reference, GroupRef)
        _require_tuple_of("scope", self.scope, Dimension)
        _require_tuple_of("component_results", self.component_results, ComponentComparison)
        _require_type("outcome", self.outcome, SavingsOutcome)
        _require_tuple_of("conditions", self.conditions, ComparisonCondition)
        _require_tuple_of("reasons", self.reasons, SavingsReason)
        _require_aware_time("evaluated_at", self.evaluated_at)
        _require_declaration_order("conditions", self.conditions, ComparisonCondition)
        _require_declaration_order("reasons", self.reasons, SavingsReason)
        if not self.scope or len(set(self.scope)) != len(self.scope):
            raise ValueError("scope must name at least one dimension, each once")
        if len(self.component_results) != len(self.scope):
            raise ValueError("there is exactly one component result per scoped dimension")
        for dimension, item in zip(self.scope, self.component_results):
            if item.left.dimension != dimension or item.right.dimension != dimension:
                raise ValueError("component results follow the scope, one dimension each")
            if item.left.group != self.candidate or item.right.group != self.reference:
                raise ValueError("each component result compares the candidate (left) with the reference (right)")
            if item.evaluated_at != self.evaluated_at:
                raise ValueError("each component result is evaluated at the qualification's time")
        defining = DEFINING_DIFFERENCE[self.qualifier]
        expected = {condition for item in self.component_results for condition in item.conditions} - {defining}
        if set(self.conditions) != expected:
            raise ValueError("conditions must be the results' conditions without the defining difference")
        higher = any(item.direction is ComparisonDirection.HIGHER for item in self.component_results)
        if (SavingsReason.KNOWN_HIGHER_COMPONENT in self.reasons) != higher:
            raise ValueError("KNOWN_HIGHER_COMPONENT is present exactly when a result is HIGHER")
        others = tuple(reason for reason in self.reasons if reason is not SavingsReason.NO_LOWER_COMPONENT)
        step_d = not _decided_before_lower(self.component_results, others) and not any(
            item.direction is ComparisonDirection.LOWER for item in self.component_results)
        if (SavingsReason.NO_LOWER_COMPONENT in self.reasons) != step_d:
            raise ValueError("NO_LOWER_COMPONENT is present exactly when step (d) decides")
        if self.outcome is not savings_outcome(self.component_results, self.reasons, self.conditions):
            raise ValueError("outcome must be the AM-10 §4 outcome of the record's own fields")

    @property
    def component_reasons(self) -> tuple[ComparisonReason, ...]:
        """Every reason of every component result, once each, in declaration order."""
        found = {reason for item in self.component_results for reason in item.reasons}
        return tuple(reason for reason in ComparisonReason if reason in found)


# --- Gate 1b U6b: factual classifications and facts (C.9, E.1; AM-4, AM-7 §5, AM-15 §2) ---

PROGRAM_APPLICABILITY_UNRESOLVED = "program_applicability_unresolved"


class ClassificationKind(enum.Enum):
    """The §C.9 classification kinds. FREE is decided elsewhere (AM-1 §2)."""

    NORMAL_LIST = "normal_list"
    DISCOUNT = "discount"
    PROMOTION = "promotion"
    TIME_LIMITED = "time_limited"
    FREE = "free"
    BATCH = "batch"
    SERVICE_TIER = "service_tier"
    TIME_WINDOW = "time_window"


_DIMENSION_KIND_ORDER = {kind: index for index, kind in enumerate(DimensionKind)}


def dimension_sort_key(dimension: Dimension) -> tuple[int, str]:
    """The canonical order of dimensions: by kind in declaration order, then by the OTHER name."""
    _require_type("dimension", dimension, Dimension)
    return (_DIMENSION_KIND_ORDER[dimension.kind], dimension.other or "")


@dataclass(frozen=True)
class Classification:
    """C.9: one factual classification of one occurrence of an offer. ``group_index`` names the
    price group it rests on, and is None exactly for PROMOTION, which rests on the offer's
    program references (AM-15 §4). A classification never claims a saving."""

    kind: ClassificationKind
    offer_id: str
    occurrence_index: int
    group_index: int | None
    rule_id: str
    rule_version: int
    justification: tuple[EvidenceRef, ...]
    depends_on: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_type("kind", self.kind, ClassificationKind)
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_optional_type("group_index", self.group_index, int)
        _require_type("rule_id", self.rule_id, str)
        _require_int("rule_version", self.rule_version)
        _require_tuple_of("justification", self.justification, EvidenceRef)
        _require_tuple_of("depends_on", self.depends_on, str)
        if self.occurrence_index < 0:
            raise ValueError("occurrence_index must be >= 0")
        if self.group_index is not None and self.group_index < 0:
            raise ValueError("group_index must be >= 0")
        if (self.group_index is None) != (self.kind is ClassificationKind.PROMOTION):
            raise ValueError("group_index is None exactly for a PROMOTION classification")
        _require_nonblank("rule_id", self.rule_id)
        if self.rule_version < 1:
            raise ValueError("rule_version must be >= 1")
        if not self.justification:
            raise ValueError("a classification needs at least one evidence ref")
        if not self.depends_on:
            raise ValueError("a classification depends on at least one part of the state")
        if any(not item.strip() for item in self.depends_on):
            raise ValueError("depends_on must not hold a blank pointer")
        if any(later <= earlier for earlier, later in zip(self.depends_on, self.depends_on[1:])):
            raise ValueError("depends_on must be sorted without repeats")


@dataclass(frozen=True)
class ZeroRateFact:
    """AM-4: the zero rates of one price group. The fact exists only when at least one
    established rate is KNOWN zero, and it implies neither FREE nor any assurance."""

    offer_id: str
    occurrence_index: int
    group_index: int
    zero_dimensions: tuple[Dimension, ...]
    nonzero_known_dimensions: tuple[Dimension, ...]
    unresolved_required_dimensions: tuple[Dimension, ...]

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_int("group_index", self.group_index)
        names = ("zero_dimensions", "nonzero_known_dimensions", "unresolved_required_dimensions")
        for name in names:
            _require_tuple_of(name, getattr(self, name), Dimension)
        if self.occurrence_index < 0 or self.group_index < 0:
            raise ValueError("occurrence_index and group_index must be >= 0")
        for name in names:
            keys = [dimension_sort_key(item) for item in getattr(self, name)]
            if any(later <= earlier for earlier, later in zip(keys, keys[1:])):
                raise ValueError(f"{name} must be in dimension order without repeats")
        if not self.zero_dimensions:
            raise ValueError("a zero-rate fact has at least one zero dimension")
        every = [item for name in names for item in getattr(self, name)]
        if len(set(every)) != len(every):
            raise ValueError("a dimension is in at most one of the three sets")


@dataclass(frozen=True)
class UnresolvedProgramFact:
    """AM-7 §5: one program reference of an occurrence whose meaning is not established. It is
    reported only: the offer is not split and nothing is merged."""

    offer_id: str
    occurrence_index: int
    reference: str
    kind: ProgramReferenceKind

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_nonblank("reference", self.reference)
        _require_type("kind", self.kind, ProgramReferenceKind)
        if self.occurrence_index < 0:
            raise ValueError("occurrence_index must be >= 0")

    @property
    def code(self) -> str:
        return PROGRAM_APPLICABILITY_UNRESOLVED


# --- Gate 1b U6c: FREE discovery (AM-1 to AM-6, AM-16) ---


class FreeBasisKind(enum.Enum):
    ZERO_PRIMARY_RATES = "zero_primary_rates"
    DECLARED_FREE_CONDITION = "declared_free_condition"     # reserved: nothing in Gate 1b produces it


class FreeAssurance(enum.Enum):
    """Strongest first."""

    VERIFIED = "verified"
    QUALIFIED = "qualified"
    POSSIBLE = "possible"


class FreeWarningCode(enum.Enum):
    ADDITIONAL_CHARGES_UNRESOLVED = "additional_charges_unresolved"
    KNOWN_ADDITIONAL_CHARGE = "known_additional_charge"
    USAGE_LIMITED = "usage_limited"
    USAGE_LIMIT_UNKNOWN = "usage_limit_unknown"
    OVERAGE_CHARGES_UNKNOWN = "overage_charges_unknown"
    TEMPORARY_FREE = "temporary_free"
    TIME_WINDOW_RESTRICTED = "time_window_restricted"
    SCHEDULE_EVALUATION_DEFERRED = "schedule_evaluation_deferred"
    ELIGIBILITY_RESTRICTED = "eligibility_restricted"
    PARTIAL_ZERO_RATE_ONLY = "partial_zero_rate_only"
    PRICING_SCOPE_INCOMPLETE = "pricing_scope_incomplete"


class ChargeScope(enum.Enum):
    WITHIN_FREE_SCOPE = "within_free_scope"
    BEYOND_ALLOWANCE = "beyond_allowance"


class FreeDealReason(enum.Enum):
    FREE_VERIFIED = "free_verified"
    FREE_QUALIFIED = "free_qualified"


_ASSURANCE_RANK = {assurance: index for index, assurance in enumerate(FreeAssurance)}
_WARNING_RANK = {code: index for index, code in enumerate(FreeWarningCode)}


def _require_pointers(name: str, value: tuple[str, ...], *, allow_empty: bool) -> None:
    """Values only: non-blank strings, sorted as plain strings, without repeats."""
    if not value and not allow_empty:
        raise ValueError(f"{name} must not be empty")
    if any(not item.strip() for item in value):
        raise ValueError(f"{name} must not hold a blank pointer")
    if any(later <= earlier for earlier, later in zip(value, value[1:])):
        raise ValueError(f"{name} must be sorted without repeats")


@dataclass(frozen=True)
class BillingScope:
    """AM-3 §2: the scope a FREE claim is asserted over. ``root`` is the pricing-record root whose
    every retained field is in scope; None puts every retained field in scope."""

    label_code: str
    root: str | None
    complete: bool

    def __post_init__(self) -> None:
        _require_type("label_code", self.label_code, str)
        _require_optional_type("root", self.root, str)
        _require_type("complete", self.complete, bool)
        _require_nonblank("label_code", self.label_code)
        if self.root is not None:
            _require_nonblank("root", self.root)


# code -> (dimension count: "none", "one" or "some"; the caps it allows)
_WARNING_SHAPES = {
    FreeWarningCode.ADDITIONAL_CHARGES_UNRESOLVED: ("none", {FreeAssurance.POSSIBLE}),
    FreeWarningCode.KNOWN_ADDITIONAL_CHARGE: ("one", {FreeAssurance.POSSIBLE, FreeAssurance.QUALIFIED}),
    FreeWarningCode.USAGE_LIMITED: ("none", {FreeAssurance.QUALIFIED}),
    FreeWarningCode.USAGE_LIMIT_UNKNOWN: ("none", {None}),
    FreeWarningCode.OVERAGE_CHARGES_UNKNOWN: ("one", {FreeAssurance.QUALIFIED, FreeAssurance.POSSIBLE}),
    FreeWarningCode.TEMPORARY_FREE: ("none", {FreeAssurance.QUALIFIED}),
    FreeWarningCode.TIME_WINDOW_RESTRICTED: ("none", {FreeAssurance.QUALIFIED}),
    FreeWarningCode.SCHEDULE_EVALUATION_DEFERRED: ("none", {FreeAssurance.QUALIFIED}),
    FreeWarningCode.ELIGIBILITY_RESTRICTED: ("none", {FreeAssurance.QUALIFIED}),
    FreeWarningCode.PARTIAL_ZERO_RATE_ONLY: ("some", {FreeAssurance.POSSIBLE}),
    FreeWarningCode.PRICING_SCOPE_INCOMPLETE: ("some", {FreeAssurance.POSSIBLE}),
}
_CHARGE_CAPS = {ChargeScope.WITHIN_FREE_SCOPE: FreeAssurance.POSSIBLE,
                ChargeScope.BEYOND_ALLOWANCE: FreeAssurance.QUALIFIED}


@dataclass(frozen=True)
class FreeWarning:
    """AM-2: one warning on a FREE assessment. ``depends_on`` points at the parts of the state the
    warning is about; ``cap`` is the strongest assurance it allows (None: no cap). A known charge
    copies its amount, so that it can never be softened."""

    code: FreeWarningCode
    cap: FreeAssurance | None
    depends_on: tuple[str, ...]
    dimensions: tuple[Dimension, ...]
    charge_scope: ChargeScope | None
    amount: Decimal | None
    scope_code: str | None

    def __post_init__(self) -> None:
        _require_type("code", self.code, FreeWarningCode)
        _require_optional_type("cap", self.cap, FreeAssurance)
        _require_tuple_of("depends_on", self.depends_on, str)
        _require_tuple_of("dimensions", self.dimensions, Dimension)
        _require_optional_type("charge_scope", self.charge_scope, ChargeScope)
        _require_optional_type("amount", self.amount, Decimal)
        _require_optional_type("scope_code", self.scope_code, str)
        _require_pointers("depends_on", self.depends_on, allow_empty=False)
        keys = [dimension_sort_key(item) for item in self.dimensions]
        if any(later <= earlier for earlier, later in zip(keys, keys[1:])):
            raise ValueError("dimensions must be in dimension order without repeats")
        count, caps = _WARNING_SHAPES[self.code]
        if {"none": len(self.dimensions) != 0, "one": len(self.dimensions) != 1,
                "some": not self.dimensions}[count]:
            raise ValueError(f"a {self.code.name} warning carries {count} dimension(s)")
        if self.code is FreeWarningCode.KNOWN_ADDITIONAL_CHARGE:
            if self.charge_scope is None or self.amount is None:
                raise ValueError("a known charge carries its charge scope and its amount")
            if not self.amount.is_finite() or not self.amount > 0:
                raise ValueError("a known charge's amount is finite and above zero")
            if self.cap is not _CHARGE_CAPS[self.charge_scope]:
                raise ValueError(f"a {self.charge_scope.name} charge caps at {_CHARGE_CAPS[self.charge_scope].name}")
        else:
            if self.charge_scope is not None or self.amount is not None:
                raise ValueError(f"a {self.code.name} warning carries no charge scope and no amount")
            if self.cap not in caps:
                raise ValueError(f"a {self.code.name} warning cannot cap at {self.cap}")
        if self.code is FreeWarningCode.PARTIAL_ZERO_RATE_ONLY:
            if self.scope_code is None:
                raise ValueError("a PARTIAL_ZERO_RATE_ONLY warning names its scope code")
            _require_nonblank("scope_code", self.scope_code)
        elif self.scope_code is not None:
            raise ValueError(f"a {self.code.name} warning carries no scope code")


def assurance_under(warnings: tuple[FreeWarning, ...]) -> FreeAssurance:
    """AM-3 step 4: the weakest cap over the warnings; VERIFIED when nothing caps."""
    _require_tuple_of("warnings", warnings, FreeWarning)
    caps = [item.cap for item in warnings if item.cap is not None]
    return max(caps, key=_ASSURANCE_RANK.__getitem__, default=FreeAssurance.VERIFIED)


@dataclass(frozen=True)
class FreeAssessment:
    """AM-1 §3: whether one price group of one occurrence is FREE, with what assurance and which
    warnings. It is time-independent; the facts at one evaluation are a FreeDiscovery."""

    offer_id: str
    occurrence_index: int
    group_index: int
    basis_kind: FreeBasisKind
    basis_components: tuple[str, ...]
    asserted_scope: BillingScope
    assurance: FreeAssurance
    warnings: tuple[FreeWarning, ...]
    unresolved: tuple[str, ...]
    rule_id: str
    rule_version: int
    justification: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_int("group_index", self.group_index)
        _require_type("basis_kind", self.basis_kind, FreeBasisKind)
        _require_tuple_of("basis_components", self.basis_components, str)
        _require_type("asserted_scope", self.asserted_scope, BillingScope)
        _require_type("assurance", self.assurance, FreeAssurance)
        _require_tuple_of("warnings", self.warnings, FreeWarning)
        _require_tuple_of("unresolved", self.unresolved, str)
        _require_type("rule_id", self.rule_id, str)
        _require_int("rule_version", self.rule_version)
        _require_tuple_of("justification", self.justification, EvidenceRef)
        if self.occurrence_index < 0 or self.group_index < 0:
            raise ValueError("occurrence_index and group_index must be >= 0")
        _require_pointers("basis_components", self.basis_components, allow_empty=False)
        _require_pointers("unresolved", self.unresolved, allow_empty=True)
        keys = [(_WARNING_RANK[item.code], item.depends_on, tuple(dimension_sort_key(d) for d in item.dimensions))
                for item in self.warnings]
        if any(later <= earlier for earlier, later in zip(keys, keys[1:])):
            raise ValueError("warnings must be ordered by code, then depends_on, then dimensions, without repeats")
        if self.assurance is not assurance_under(self.warnings):
            raise ValueError("assurance must be the weakest cap of the warnings")
        _require_nonblank("rule_id", self.rule_id)
        if self.rule_version < 1:
            raise ValueError("rule_version must be >= 1")
        if not self.justification:
            raise ValueError("an assessment needs at least one evidence ref")


@dataclass(frozen=True)
class FreeDiscovery:
    """AM-5 §8: the facts about a FREE assessment at one evaluation. Currently discoverable exactly
    when the evidence is fresh and the free group itself applies."""

    offer_id: str
    occurrence_index: int
    group_index: int
    applicability_at_now: ApplicabilityState | None
    freshness: FreshnessAssessment | None
    current_discoverable: bool

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_int("group_index", self.group_index)
        _require_optional_type("applicability_at_now", self.applicability_at_now, ApplicabilityState)
        _require_optional_type("freshness", self.freshness, FreshnessAssessment)
        _require_type("current_discoverable", self.current_discoverable, bool)
        if self.occurrence_index < 0 or self.group_index < 0:
            raise ValueError("occurrence_index and group_index must be >= 0")
        if (self.applicability_at_now is None) != (self.freshness is None):
            raise ValueError("applicability_at_now and freshness are given together or not at all")
        expected = (self.freshness is not None and self.freshness.state is FreshnessState.FRESH
                    and self.applicability_at_now in (ApplicabilityState.APPLICABLE,
                                                      ApplicabilityState.NO_DECLARED_RESTRICTION))
        if self.current_discoverable is not expected:
            raise ValueError("current_discoverable must be: fresh, and the group applies")


# --- Gate 1b U6d: deal candidates (E.7; AM-16) ---


DEAL_OUTCOMES = frozenset({SavingsOutcome.QUALIFIED, SavingsOutcome.QUALIFIED_WITH_CONDITIONS})

_QUALIFIER_RANK = {qualifier: index for index, qualifier in enumerate(SavingsQualifier)}


@dataclass(frozen=True)
class DealSaving:
    """One savings qualification that makes its candidate's offer a deal candidate. It names the
    qualification; the report holds the qualification with its results, reasons and conditions."""

    qualifier: SavingsQualifier
    candidate: GroupRef
    reference: GroupRef
    outcome: SavingsOutcome

    def __post_init__(self) -> None:
        _require_type("qualifier", self.qualifier, SavingsQualifier)
        _require_type("candidate", self.candidate, GroupRef)
        _require_type("reference", self.reference, GroupRef)
        _require_type("outcome", self.outcome, SavingsOutcome)
        if self.outcome not in DEAL_OUTCOMES:
            raise ValueError("outcome must be QUALIFIED or QUALIFIED_WITH_CONDITIONS")


@dataclass(frozen=True)
class DealFree:
    """What one currently discoverable FREE price group contributes. The assessment, with every
    warning, is found in the report by its group index."""

    group_index: int
    reason: FreeDealReason

    def __post_init__(self) -> None:
        _require_int("group_index", self.group_index)
        _require_type("reason", self.reason, FreeDealReason)
        if self.group_index < 0:
            raise ValueError("group_index must be >= 0")


def deal_saving_sort_key(item: DealSaving) -> tuple:
    """Qualifier in declaration order, candidate group, then the reference group."""
    _require_type("item", item, DealSaving)
    return (_QUALIFIER_RANK[item.qualifier], item.candidate.group_index, item.reference.offer_id,
            item.reference.occurrence_index, item.reference.group_index)


@dataclass(frozen=True)
class DealCandidate:
    """§E.7: the one deal entry of an offer, about one occurrence. Observed decreases are a separate
    label beside the savings and the FREE reasons: ``observed_decreases`` holds the indexes, in that
    occurrence's state, of the price groups with an observed decrease. No record holds a percentage or
    a classification."""

    offer_id: str
    occurrence_index: int
    savings: tuple[DealSaving, ...]
    free: tuple[DealFree, ...]
    observed_decreases: tuple[int, ...]

    def __post_init__(self) -> None:
        _require_type("offer_id", self.offer_id, str)
        _require_int("occurrence_index", self.occurrence_index)
        _require_tuple_of("savings", self.savings, DealSaving)
        _require_tuple_of("free", self.free, DealFree)
        _require_tuple_of("observed_decreases", self.observed_decreases, int)
        if self.occurrence_index < 0:
            raise ValueError("occurrence_index must be >= 0")
        for item in self.savings:
            if (item.candidate.offer_id != self.offer_id
                    or item.candidate.occurrence_index != self.occurrence_index):
                raise ValueError("every saving's candidate must be a group of this offer's occurrence")
        keys = [deal_saving_sort_key(item) for item in self.savings]
        if any(later <= earlier for earlier, later in zip(keys, keys[1:])):
            raise ValueError("savings must be ordered by deal_saving_sort_key, without repeats")
        groups = [item.group_index for item in self.free]
        if any(later <= earlier for earlier, later in zip(groups, groups[1:])):
            raise ValueError("free must be ordered by group_index, without repeats")
        decreases = self.observed_decreases
        if any(item < 0 for item in decreases):
            raise ValueError("observed_decreases must be >= 0")
        if any(later <= earlier for earlier, later in zip(decreases, decreases[1:])):
            raise ValueError("observed_decreases must be strictly increasing")
        if not self.savings and not self.free and not decreases:
            raise ValueError("a deal candidate needs a saving, a FREE reason or an observed decrease")

"""Pure time primitives for Gate 1b U2 (Revision 2 §F.1–F.4, AM-15).

Applicability and freshness are independent: neither reads the other's inputs.
``now`` is always a parameter; nothing here reads a clock. Instants compare as
aware datetimes, intervals are half-open ``[start, end)`` and there is no grace
period. Recurring schedules are never evaluated.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Mapping

from .model import (
    ApplicabilityState, CapSource, CurrentStatus, FreshnessAssessment, FreshnessBasisKind,
    FreshnessCategory, FreshnessState, NotCurrentReason, Presence, TimeRestriction, TimeRestrictionKind,
)
from .values import Value, ValueState


def _is_aware_datetime(value: object) -> bool:
    return type(value) is datetime and value.tzinfo is not None and value.utcoffset() is not None


def require_now(now: datetime, *, not_before: datetime | None = None) -> datetime:
    """Return ``now`` if it is an aware datetime not earlier than ``not_before`` (§F.4)."""
    if not _is_aware_datetime(now):
        raise ValueError("now must be a timezone-aware datetime")
    if not_before is not None:
        if not _is_aware_datetime(not_before):
            raise ValueError("not_before must be a timezone-aware datetime")
        if now < not_before:
            raise ValueError("now must not be earlier than not_before")
    return now


def _boundary(name: str, value: Value) -> datetime | None:
    """A KNOWN boundary's instant; None for MISSING. Other states are handled by the caller."""
    if value.state is ValueState.KNOWN:
        if type(value.value) is not datetime:
            raise TypeError(f"a KNOWN {name} boundary must be a datetime")
        return value.value
    return None


def evaluate_restriction(restriction: TimeRestriction, now: datetime) -> ApplicabilityState:
    """Evaluate one price group's time restriction at ``now`` (§F.2, AM-15 §2–3)."""
    require_now(now)
    if type(restriction) is not TimeRestriction:
        raise TypeError("restriction must be a TimeRestriction")
    kind = restriction.kind
    if kind is TimeRestrictionKind.NO_DECLARED_RESTRICTION:
        return ApplicabilityState.NO_DECLARED_RESTRICTION
    if kind is TimeRestrictionKind.RECURRING:
        return ApplicabilityState.SCHEDULE_UNEVALUATED
    if kind is TimeRestrictionKind.RESTRICTION_UNRESOLVED:
        return ApplicabilityState.RESTRICTION_UNRESOLVED
    start = _boundary("start", restriction.start)
    end = _boundary("end", restriction.end)
    # E2: only a MISSING boundary is "not declared"; every other non-KNOWN state is unresolved.
    for value in (restriction.start, restriction.end):
        if value.state not in (ValueState.KNOWN, ValueState.MISSING):
            return ApplicabilityState.RESTRICTION_UNRESOLVED
    if start is None and end is None:
        return ApplicabilityState.NO_DECLARED_RESTRICTION
    if start is not None and end is not None and end <= start:
        return ApplicabilityState.RESTRICTION_UNRESOLVED
    if start is not None and now < start:
        return ApplicabilityState.NOT_YET_APPLICABLE
    if end is not None and now >= end:
        return ApplicabilityState.EXPIRED
    return ApplicabilityState.APPLICABLE


def is_applicable(state: ApplicabilityState) -> bool:
    """True for APPLICABLE and NO_DECLARED_RESTRICTION only (AM-15 §6)."""
    if type(state) is not ApplicabilityState:
        raise TypeError("state must be an ApplicabilityState")
    return state in (ApplicabilityState.APPLICABLE, ApplicabilityState.NO_DECLARED_RESTRICTION)


# E6: evidence-age limits per category (§F.3).
FRESHNESS_LIMITS: Mapping[FreshnessCategory, timedelta] = MappingProxyType({
    FreshnessCategory.LIVE_FEED: timedelta(hours=24),
    FreshnessCategory.CURATED_TIME_BOUND: timedelta(hours=24),
    FreshnessCategory.FREE_TIER_LIMITS: timedelta(days=7),
    FreshnessCategory.CURATED_STABLE: timedelta(days=7),
})

# E6: which published caps each category uses. LIVE_FEED is never capped (AM-15 §1).
_CAPS_USED: Mapping[FreshnessCategory, frozenset[CapSource]] = MappingProxyType({
    FreshnessCategory.LIVE_FEED: frozenset(),
    FreshnessCategory.CURATED_TIME_BOUND: frozenset({CapSource.PUBLISHED_EXPIRY}),
    FreshnessCategory.FREE_TIER_LIMITS: frozenset({CapSource.PUBLISHED_EXPIRY, CapSource.PUBLISHED_CHANGE_DATE}),
    FreshnessCategory.CURATED_STABLE: frozenset({CapSource.PUBLISHED_EXPIRY, CapSource.PUBLISHED_CHANGE_DATE}),
})

# E9: accepted basis kinds per category.
_BASIS_KINDS: Mapping[FreshnessCategory, frozenset[FreshnessBasisKind]] = MappingProxyType({
    FreshnessCategory.LIVE_FEED: frozenset({FreshnessBasisKind.OBSERVED}),
    FreshnessCategory.CURATED_TIME_BOUND: frozenset({FreshnessBasisKind.VERIFIED}),
    FreshnessCategory.FREE_TIER_LIMITS: frozenset({FreshnessBasisKind.OBSERVED, FreshnessBasisKind.VERIFIED}),
    FreshnessCategory.CURATED_STABLE: frozenset({FreshnessBasisKind.VERIFIED}),
})


def _known_instant(name: str, value: Value) -> datetime:
    if type(value.value) is not datetime:
        raise TypeError(f"a KNOWN {name} must be a datetime")
    return value.value


def assess_freshness(category: FreshnessCategory, basis_kind: FreshnessBasisKind, basis_time: Value,
                     now: datetime, *, published_expiry: Value | None = None,
                     published_change_date: Value | None = None) -> FreshnessAssessment:
    """Assess evidence freshness at ``now`` (§F.3, C.8, AM-15 §1). Reads no applicability input."""
    require_now(now)
    if type(category) is not FreshnessCategory:
        raise TypeError("category must be a FreshnessCategory")
    if type(basis_kind) is not FreshnessBasisKind:
        raise TypeError("basis_kind must be a FreshnessBasisKind")
    if type(basis_time) is not Value:
        raise TypeError("basis_time must be a Value")
    for name, cap in (("published_expiry", published_expiry), ("published_change_date", published_change_date)):
        if cap is not None and type(cap) is not Value:
            raise TypeError(f"{name} must be a Value or None")
    if basis_kind not in _BASIS_KINDS[category]:
        raise ValueError(f"{category.name} freshness requires a basis of "
                         + " or ".join(sorted(kind.name for kind in _BASIS_KINDS[category])))

    def unverifiable() -> FreshnessAssessment:
        return FreshnessAssessment(category, basis_kind, basis_time, None, None, FreshnessState.UNVERIFIABLE)

    if basis_time.state is not ValueState.KNOWN:
        return unverifiable()
    try:
        limit_deadline = _known_instant("basis_time", basis_time) + FRESHNESS_LIMITS[category]
    except OverflowError:
        return unverifiable()

    # E8: candidates in tie-break order; a later candidate wins only when strictly earlier.
    candidates: list[tuple[CapSource, datetime]] = [(CapSource.LIMIT, limit_deadline)]
    used = _CAPS_USED[category]
    for source, cap in ((CapSource.PUBLISHED_EXPIRY, published_expiry),
                        (CapSource.PUBLISHED_CHANGE_DATE, published_change_date)):
        if source not in used or cap is None or cap.state is ValueState.MISSING:
            continue
        if cap.state is not ValueState.KNOWN:
            return unverifiable()                                   # E7
        candidates.append((source, _known_instant(source.value, cap)))
    cap_source, deadline = candidates[0]
    for source, instant in candidates[1:]:
        if instant < deadline:
            cap_source, deadline = source, instant
    state = FreshnessState.FRESH if now < deadline else FreshnessState.STALE
    return FreshnessAssessment(category, basis_kind, basis_time, deadline, cap_source, state)


def summarize_status(presence: Presence, freshness: FreshnessState | None,
                     group_states: tuple[ApplicabilityState, ...]) -> CurrentStatus:
    """Summary current status from the separate facts (AM-15 §5–6).

    Current iff present, fresh and at least one group applicable. Group reasons count
    only when no group applies; every reason found is kept, in priority order.
    """
    if type(presence) is not Presence:
        raise TypeError("presence must be a Presence")
    if freshness is not None and type(freshness) is not FreshnessState:
        raise TypeError("freshness must be a FreshnessState or None")
    if type(group_states) is not tuple or any(type(s) is not ApplicabilityState for s in group_states):
        raise TypeError("group_states must be a tuple of ApplicabilityState")
    if presence is Presence.PRESENT:
        if not group_states:
            raise ValueError("a PRESENT offer has at least one price group")       # E12
        if freshness is None:
            raise ValueError("a PRESENT offer requires a freshness state")
    reasons: set[NotCurrentReason] = set()
    if presence is not Presence.PRESENT:
        reasons.add(NotCurrentReason[presence.name])
    if freshness is FreshnessState.UNVERIFIABLE:
        reasons.add(NotCurrentReason.UNVERIFIABLE)
    elif freshness is FreshnessState.STALE:
        reasons.add(NotCurrentReason.STALE)
    if not any(is_applicable(state) for state in group_states):
        reasons.update(NotCurrentReason[state.name] for state in group_states)
    if not reasons:
        return CurrentStatus(True, None, ())
    ordered = tuple(reason for reason in NotCurrentReason if reason in reasons)
    return CurrentStatus(False, ordered[0], ordered)

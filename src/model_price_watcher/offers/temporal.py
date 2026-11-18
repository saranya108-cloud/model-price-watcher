"""Pure time primitives for Gate 1b U2 (Revision 2 §F.1–F.4, AM-15).

Applicability and freshness are independent: neither reads the other's inputs.
``now`` is always a parameter; nothing here reads a clock. Instants compare as
aware datetimes, intervals are half-open ``[start, end)`` and there is no grace
period. Recurring schedules are never evaluated.
"""

from __future__ import annotations

from datetime import datetime

from .model import ApplicabilityState, TimeRestriction, TimeRestrictionKind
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

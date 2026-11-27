"""The Cheaper Inference v1 legacy event projection (Amendment 1 AM-12; Revision 2 §C.12, §E.8).

The accepted legacy analysis, ``advertised_detection.analyze_advertised_history``,
is the sole authority on Cheaper Inference price changes. It is run once per
prefix of the stream history, each prefix evaluated at its own completion, and
every distinct decrease event it reports is mapped, unchanged, onto the two
occurrences the offers reducer built for it. This module compares no two prices
and computes no percentage.

No wall clock, no randomness, no float and no exception handling: an error of
the legacy analysis propagates unchanged (C34).
"""

from __future__ import annotations

from model_price_watcher.advertised_detection import analyze_advertised_history

from .canonical import encode_tagged, tag
from .identity import offer_id
from .model import (
    ChangeAggregate, ChangeDirection, Dimension, DimensionChange, DimensionKind, LegacyClearReason, LegacyEvent,
    ObservedPriceChange, PercentageStatus,
)
from .policies import ci_v1

_IN = Dimension(DimensionKind.INPUT_TOKENS, None)
_OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
_RESET_CLEARS = frozenset({"ABSENCE", "BASIS_CHANGED", "QUOTE_UNSUPPORTED", "TIME_ORDER_RESET", "UNKNOWN_COMPONENT"})
_AGGREGATE_CLEARS = frozenset({"INCREASE", "MIXED"})


class LegacyProjectionError(RuntimeError):
    """The legacy analysis and the offers reduction disagree, or a legacy result has no projection."""


def prefix_reports(frames: tuple) -> tuple:
    """The legacy report of every prefix of ``frames``, each evaluated at its own completion (AM-12 §2)."""
    if type(frames) is not tuple:
        raise TypeError("frames must be a tuple")
    return tuple(analyze_advertised_history(frames[:count], now=frames[count - 1].snapshot.completed_at)
                 for count in range(1, len(frames) + 1))


def _identity(event) -> tuple:
    return (event.previous_snapshot_id, event.current_snapshot_id)


def _clear_reason(detection) -> LegacyClearReason:
    """Why a carried event ended at this detection (C29)."""
    if detection.decrease_event is not None:
        return LegacyClearReason.DECREASE
    reset = detection.reset_reason
    if reset is not None and reset.value in _RESET_CLEARS:
        return LegacyClearReason[reset.value]
    if detection.comparison is not None and detection.comparison.aggregate.value in _AGGREGATE_CLEARS:
        return LegacyClearReason[detection.comparison.aggregate.value]
    raise LegacyProjectionError(f"the legacy event of {detection.offering_id!r} ended without an explained reason")


def legacy_events(frames: tuple) -> tuple:
    """One ``(offering_id, event, active_through_snapshot_id, cleared_by)`` per distinct decrease event,
    sorted by offering id, then by order of appearance (AM-12 §3)."""
    events = []             # [offering id, event, active through, cleared by], in order of appearance
    carried = {}            # offering id -> index in ``events`` of the event being carried
    for report in prefix_reports(frames):
        snapshot_id = report.latest_snapshot_id
        seen = set()
        for detection in report.offerings:
            name = detection.offering_id
            seen.add(name)
            event = detection.decrease_event
            if name in carried:
                held = events[carried[name]]
                if event is not None and _identity(event) == _identity(held[1]):
                    held[2] = snapshot_id
                    continue
                held[3] = _clear_reason(detection)
                del carried[name]
            if event is not None:
                if event.current_snapshot_id != snapshot_id:
                    raise LegacyProjectionError(f"a decrease event of {name!r} appeared after its own snapshot")
                carried[name] = len(events)
                events.append([name, event, snapshot_id, None])
        if not seen >= carried.keys():
            raise LegacyProjectionError("the offering of a carried legacy event is missing from a later report")
    return tuple(tuple(item) for item in sorted(events, key=lambda item: item[0]))


def _change(change, dimension: Dimension) -> DimensionChange:
    return DimensionChange(dimension, change.previous, change.current, ChangeDirection[change.direction.value],
                           change.percentage, PercentageStatus[change.percentage_status.value])


def _context(state) -> str:
    """The canonical text of a state with every component amount left out (§E.8)."""
    groups = tuple((group.applicability,
                    tuple((c.dimension, c.commercial_role, c.currency, c.unit) for c in group.components))
                   for group in state.price_groups)
    return encode_tagged(tag((groups, state.conditions, state.eligibility, state.usage_limits,
                              state.program_references, state.uninterpreted)))


def project(frames: tuple, reduction) -> tuple:
    """One ``ObservedPriceChange`` per legacy decrease event of ``frames``, attached to the occurrences of
    ``reduction`` (a reduction of the same frames), in ``(offer_id, to_occurrence)`` order."""
    offers = {offer.offer_id: offer for offer in reduction.offers}
    made = []
    for name, event, through, cleared_by in legacy_events(frames):
        identifier = offer_id(ci_v1.offer_key(name))
        offer = offers.get(identifier)
        if offer is None:
            raise LegacyProjectionError(f"no offer for the legacy event of {name!r}")
        later = [index for index, item in enumerate(offer.occurrences)
                 if item.first_snapshot_id == event.current_snapshot_id]
        if len(later) != 1 or later[0] < 1:
            raise LegacyProjectionError(f"no occurrence starts at snapshot {event.current_snapshot_id} for {name!r}")
        before, after = offer.occurrences[later[0] - 1], offer.occurrences[later[0]]
        if (before.last_snapshot_id != event.previous_snapshot_id or after.first_observed_at != event.observed_at
                or before.presence_episode != after.presence_episode):
            raise LegacyProjectionError(f"the occurrences of {name!r} do not match its legacy event")
        made.append(ObservedPriceChange(
            identifier, later[0] - 1, later[0], event.previous_snapshot_id, event.current_snapshot_id,
            event.observed_at, (_change(event.input, _IN), _change(event.output, _OUT)), ChangeAggregate.DECREASE,
            _context(before.state) != _context(after.state), LegacyEvent(through, cleared_by)))
    return tuple(sorted(made, key=lambda item: (item.offer_id, item.to_occurrence)))


def current_events(changes: tuple) -> tuple:
    """The changes that are still the legacy analysis's current decrease events (AM-12 §4)."""
    return tuple(item for item in changes if item.legacy is not None and item.legacy.cleared_by is None)

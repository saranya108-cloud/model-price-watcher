"""Observed price changes and deal candidates (Revision 2 §C.12, §E.7, §E.8; Amendment 1 AM-16).

An observed price change is a neutral fact about two adjacent occurrences of one offer: it is
never a classification, a discount or a saving, and it carries no rule. This module is not used
for Cheaper Inference v1 changes, which come only from the accepted legacy projection
(``changes_ci_v1``, AM-12). A deal candidate is built from the facts of one evaluation that the
caller passes in.

Pure functions over the values given: no wall clock, no randomness, no float and no exception
handling.
"""

from __future__ import annotations

from decimal import Decimal

from model_price_watcher.detection import compare_component

from .canonical import encode_tagged, tag
from .free import free_deal_reason, free_discovery
from .identity import content_tree
from .model import (
    DEAL_OUTCOMES, ChangeAggregate, ChangeDirection, CloseReason, CommercialRole, DealCandidate, DealFree, DealSaving,
    Dimension, DimensionChange, FreeAssessment, ObservedPriceChange, Offer, OfferEvaluation, OfferState,
    PercentageStatus, PriceComponent, PriceGroup, SavingsQualification, aggregate_direction, deal_saving_sort_key,
    dimension_sort_key,
)
from .values import Value, ValueState


def _rates(group: PriceGroup) -> dict[Dimension, PriceComponent]:
    """The group's rate for each dimension: its EFFECTIVE component where it has one, otherwise its
    LIST component. A REFERENCE_CLAIM component is never a rate."""
    rates = {}
    for component in group.components:
        if component.commercial_role is CommercialRole.EFFECTIVE:
            rates[component.dimension] = component
        elif component.commercial_role is CommercialRole.LIST:
            rates.setdefault(component.dimension, component)
    return rates


def context_text(state: OfferState) -> str:
    """The canonical text of everything in ``state`` except the amounts of its rates, with no
    provenance (§E.8). Only the equality of two texts has a meaning."""
    if type(state) is not OfferState:
        raise TypeError("state must be an OfferState")
    groups = []
    for group in state.price_groups:
        rates = _rates(group)
        components = tuple(
            ("a", (tag(component.dimension), tag(component.commercial_role),
                   ("n",) if rates.get(component.dimension) is component else tag(component.amount),
                   tag(component.currency), tag(component.unit)))
            for component in group.components)
        groups.append(("a", (tag(group.applicability), ("a", components))))
    rest = content_tree(price_groups=(), conditions=state.conditions, eligibility=state.eligibility,
                        usage_limits=state.usage_limits, program_references=state.program_references,
                        uninterpreted=state.uninterpreted)
    return encode_tagged(("a", (("a", tuple(groups)), rest)))


def _check_amounts(offer: Offer) -> None:
    """A KNOWN amount must be a non-negative Decimal, in every component of every occurrence."""
    for occurrence in offer.occurrences:
        for group in occurrence.state.price_groups:
            for component in group.components:
                if component.amount.state is ValueState.KNOWN:
                    if type(component.amount.value) is not Decimal:
                        raise TypeError("a KNOWN amount must be a Decimal")
                    if component.amount.value < 0:
                        raise ValueError("a KNOWN amount must not be negative")


def _same(first: Value, second: Value) -> bool:
    return encode_tagged(tag(first)) == encode_tagged(tag(second))


def _same_rate(first: PriceComponent | None, second: PriceComponent | None) -> bool:
    if first is None or second is None:
        return first is None and second is None
    return (_same(first.amount, second.amount) and _same(first.currency, second.currency)
            and _same(first.unit, second.unit))


def _known_amount(component: PriceComponent) -> Decimal | None:
    return component.amount.value if component.amount.state is ValueState.KNOWN else None


def _dimension_change(dimension: Dimension, before: PriceComponent | None,
                      after: PriceComponent | None) -> DimensionChange:
    """Amounts are compared only in one known billing: the same KNOWN currency and the same KNOWN unit."""
    previous = current = None
    if before is not None and after is not None:
        billing = (before.currency, after.currency, before.unit, after.unit)
        if (all(item.state is ValueState.KNOWN for item in billing) and _same(before.currency, after.currency)
                and _same(before.unit, after.unit)):
            previous, current = _known_amount(before), _known_amount(after)
    result = compare_component(previous=previous, current=current)
    return DimensionChange(dimension, result.previous, result.current, ChangeDirection[result.direction.name],
                           result.percentage, PercentageStatus[result.percentage_status.name])


def observed_changes(offer: Offer) -> tuple[ObservedPriceChange, ...]:
    """The observed price changes of ``offer``, in occurrence order. A pair of adjacent occurrences is
    considered only within one presence episode, in time order, and only when each state has exactly
    one price group; a pair whose rates are all the same gives no change."""
    if type(offer) is not Offer:
        raise TypeError("offer must be an Offer")
    _check_amounts(offer)
    made = []
    for index in range(1, len(offer.occurrences)):
        before, after = offer.occurrences[index - 1], offer.occurrences[index]
        if before.close_reason is not CloseReason.CONTENT_CHANGED:
            continue
        if not after.first_observed_at > before.last_observed_at:
            continue
        if len(before.state.price_groups) != 1 or len(after.state.price_groups) != 1:
            continue
        old, new = _rates(before.state.price_groups[0]), _rates(after.state.price_groups[0])
        dimensions = sorted(set(old) | set(new), key=dimension_sort_key)
        if all(_same_rate(old.get(dimension), new.get(dimension)) for dimension in dimensions):
            continue
        found = tuple(_dimension_change(dimension, old.get(dimension), new.get(dimension))
                      for dimension in dimensions)
        made.append(ObservedPriceChange(
            offer.offer_id, index - 1, index, before.last_snapshot_id, after.first_snapshot_id,
            after.first_observed_at, found, aggregate_direction(tuple(item.direction for item in found)),
            context_text(before.state) != context_text(after.state), None))
    return tuple(made)


def _require_tuple_of(name: str, value: object, kind: type) -> None:
    if type(value) is not tuple or any(type(item) is not kind for item in value):
        raise TypeError(f"{name} must be a tuple of {kind.__name__}")


def deal_candidate(offer: Offer, evaluation: OfferEvaluation, *, assessments: tuple[FreeAssessment, ...],
                   qualifications: tuple[SavingsQualification, ...],
                   changes: tuple[ObservedPriceChange, ...]) -> DealCandidate | None:
    """§E.7: the deal entry of ``offer`` at ``evaluation``, about its latest occurrence, or None.
    A reason is a currently discoverable FREE group (AM-16), a qualified saving of a group of the
    latest occurrence, or an observed decrease into the latest occurrence with an unchanged context.
    Classifications are not an input."""
    if type(offer) is not Offer:
        raise TypeError("offer must be an Offer")
    if type(evaluation) is not OfferEvaluation:
        raise TypeError("evaluation must be an OfferEvaluation")
    _require_tuple_of("assessments", assessments, FreeAssessment)
    _require_tuple_of("qualifications", qualifications, SavingsQualification)
    _require_tuple_of("changes", changes, ObservedPriceChange)
    latest = len(offer.occurrences) - 1
    if evaluation.offer_id != offer.offer_id:
        raise ValueError("the evaluation must be about this offer")
    if evaluation.presence is not offer.presence:
        raise ValueError("the evaluation's presence is not the offer's")
    if any(item.offer_id != offer.offer_id for item in assessments):
        raise ValueError("every assessment must be about this offer")
    if any(item.candidate.offer_id != offer.offer_id for item in qualifications):
        raise ValueError("every qualification's candidate must be a group of this offer")
    if any(item.offer_id != offer.offer_id for item in changes):
        raise ValueError("every change must be about this offer")
    if any(item.to_occurrence > latest for item in changes):
        raise ValueError("a change leads into an occurrence the offer does not have")
    into_latest = [item for item in changes if item.to_occurrence == latest]
    if len(into_latest) > 1:
        raise ValueError("at most one change leads into the latest occurrence")
    if not evaluation.status.current:
        return None
    free = []
    for assessment in assessments:
        reason = free_deal_reason(assessment, free_discovery(offer, assessment, evaluation))
        if reason is not None:
            free.append(DealFree(assessment.group_index, reason))
    savings = [DealSaving(item.qualifier, item.candidate, item.reference, item.outcome) for item in qualifications
               if item.candidate.occurrence_index == latest and item.outcome in DEAL_OUTCOMES]
    decrease = any(item.aggregate is ChangeAggregate.DECREASE and not item.context_changed
                   and (item.legacy is None or item.legacy.cleared_by is None) for item in into_latest)
    if not free and not savings and not decrease:
        return None
    return DealCandidate(offer.offer_id, latest, tuple(sorted(savings, key=deal_saving_sort_key)),
                         tuple(sorted(free, key=lambda item: item.group_index)), decrease)

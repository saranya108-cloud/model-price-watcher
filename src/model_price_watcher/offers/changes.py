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
from .temporal import is_applicable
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
    """Each side keeps its KNOWN amount, except that two rates are never compared in different or
    unknown billing: then neither amount is given. A rate on one side only has an UNKNOWN direction."""
    previous = None if before is None else _known_amount(before)
    current = None if after is None else _known_amount(after)
    if before is not None and after is not None:
        billing = (before.currency, after.currency, before.unit, after.unit)
        if not (all(item.state is ValueState.KNOWN for item in billing) and _same(before.currency, after.currency)
                and _same(before.unit, after.unit)):
            previous = current = None
    result = compare_component(previous=previous, current=current)
    return DimensionChange(dimension, result.previous, result.current, ChangeDirection[result.direction.name],
                           result.percentage, PercentageStatus[result.percentage_status.name])


def _pairs(earlier: tuple[PriceGroup, ...], later: tuple[PriceGroup, ...]) -> list[tuple[int | None, int | None]]:
    """The groups of two states, paired: one group on each side is a pair whatever its applicability;
    otherwise two groups pair when their applicabilities are the same. A group with no counterpart
    stands alone. Groups of the earlier state come first, in their order, then the later state's
    groups that stand alone, in theirs."""
    if len(earlier) == 1 and len(later) == 1:
        return [(0, 0)]
    found = {encode_tagged(tag(group.applicability)): index for index, group in enumerate(later)}
    pairs = [(index, found.get(encode_tagged(tag(group.applicability)))) for index, group in enumerate(earlier)]
    paired = {second for _, second in pairs}
    return pairs + [(None, index) for index in range(len(later)) if index not in paired]


def observed_changes(offer: Offer) -> tuple[ObservedPriceChange, ...]:
    """The observed price changes of ``offer``, in occurrence order, one per price group whose rates
    changed. A pair of adjacent occurrences is considered only within one presence episode and in time
    order. Two paired groups whose rates are all the same give no change; a group with a rate and no
    counterpart always gives one, which is not comparable."""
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
        earlier, later = before.state.price_groups, after.state.price_groups
        context_changed = context_text(before.state) != context_text(after.state)
        for from_group, to_group in _pairs(earlier, later):
            old = {} if from_group is None else _rates(earlier[from_group])
            new = {} if to_group is None else _rates(later[to_group])
            dimensions = sorted(set(old) | set(new), key=dimension_sort_key)
            if not dimensions:
                continue
            if (from_group is not None and to_group is not None
                    and all(_same_rate(old.get(dimension), new.get(dimension)) for dimension in dimensions)):
                continue
            found = tuple(_dimension_change(dimension, old.get(dimension), new.get(dimension))
                          for dimension in dimensions)
            made.append(ObservedPriceChange(
                offer.offer_id, index - 1, index, before.last_snapshot_id, after.first_snapshot_id,
                after.first_observed_at, found, aggregate_direction(tuple(item.direction for item in found)),
                context_changed, None, from_group, to_group))
    return tuple(made)


def project_observed(frames: tuple, reduction) -> tuple:
    """The change projection of a policy that has no legacy projection (§E.8; AM-12 §1): the observed
    changes of every offer of ``reduction``, in its offer order. ``frames`` is not read; the signature
    is that of ``changes_ci_v1.project``."""
    return tuple(change for offer in reduction.offers for change in observed_changes(offer))


def _require_tuple_of(name: str, value: object, kind: type) -> None:
    if type(value) is not tuple or any(type(item) is not kind for item in value):
        raise TypeError(f"{name} must be a tuple of {kind.__name__}")


def deal_candidate(offer: Offer, evaluation: OfferEvaluation, *, assessments: tuple[FreeAssessment, ...],
                   qualifications: tuple[SavingsQualification, ...],
                   changes: tuple[ObservedPriceChange, ...]) -> DealCandidate | None:
    """§E.7: the deal entry of ``offer`` at ``evaluation``, about its latest occurrence, or None.
    A reason is a currently discoverable FREE group (AM-16), a qualified saving of a group of the
    latest occurrence, or an observed decrease into a group of the latest occurrence that applies now,
    with an unchanged context. Classifications are not an input."""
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
    for name in ("from_group", "to_group"):
        named = [getattr(item, name) for item in into_latest if getattr(item, name) is not None]
        if len(set(named)) != len(named):
            raise ValueError(f"two changes into the latest occurrence name the same {name}")
    groups = len(offer.occurrences[latest].state.price_groups)
    if any(item.to_group is not None and item.to_group >= groups for item in into_latest):
        raise ValueError("a change names a price group the latest occurrence does not have")
    if not evaluation.status.current:
        return None
    if len(evaluation.group_states) != groups:
        raise ValueError("the evaluation must have one state per price group of the latest occurrence")
    free = []
    for assessment in assessments:
        reason = free_deal_reason(assessment, free_discovery(offer, assessment, evaluation))
        if reason is not None:
            free.append(DealFree(assessment.group_index, reason))
    savings = [DealSaving(item.qualifier, item.candidate, item.reference, item.outcome) for item in qualifications
               if item.candidate.occurrence_index == latest and item.outcome in DEAL_OUTCOMES]
    decreases = [item.to_group for item in into_latest
                 if item.to_group is not None and item.aggregate is ChangeAggregate.DECREASE
                 and not item.context_changed and (item.legacy is None or item.legacy.cleared_by is None)
                 and is_applicable(evaluation.group_states[item.to_group])]
    if not free and not savings and not decreases:
        return None
    return DealCandidate(offer.offer_id, latest, tuple(sorted(savings, key=deal_saving_sort_key)),
                         tuple(sorted(free, key=lambda item: item.group_index)), tuple(sorted(decreases)))

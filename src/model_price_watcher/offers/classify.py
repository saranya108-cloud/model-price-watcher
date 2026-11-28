"""Factual classifications, zero-rate facts and unresolved programs (Revision 2 §C.9, §E.1; AM-4, AM-7 §5).

A classification states what the source declares about one occurrence of one offer: a list
price, a discount against the seller's own list price, an established promotion, a known end, a
batch mode, a service tier, a time window. A classification never claims a saving and never
depends on the time of evaluation; one that cannot be established is absent. FREE is not decided
here.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .model import (
    EXECUTION_MODE_BATCH, SERVICE_TIER_STANDARD, BillingUnit, Classification, ClassificationKind, CommercialRole,
    Dimension, Offer, PriceComponent, PriceGroup, ProgramReferenceKind, StateOccurrence, TimeRestrictionKind,
    UnresolvedProgramFact, ZeroRateFact, dimension_sort_key,
)
from .registry import ClassificationRule
from .values import ValueState

RULE_NORMAL_LIST = ClassificationRule("cls.normal_list", 1)
RULE_DISCOUNT = ClassificationRule("cls.discount.list_effective", 1)
RULE_PROMOTION = ClassificationRule("cls.promotion.established", 1)
RULE_TIME_LIMITED = ClassificationRule("cls.time_limited", 1)
RULE_BATCH = ClassificationRule("cls.batch", 1)
RULE_SERVICE_TIER = ClassificationRule("cls.service_tier", 1)
RULE_TIME_WINDOW = ClassificationRule("cls.time_window", 1)
RULES = (RULE_NORMAL_LIST, RULE_DISCOUNT, RULE_PROMOTION, RULE_TIME_LIMITED, RULE_BATCH, RULE_SERVICE_TIER,
         RULE_TIME_WINDOW)

_RULE_OF = {
    ClassificationKind.NORMAL_LIST: RULE_NORMAL_LIST,
    ClassificationKind.DISCOUNT: RULE_DISCOUNT,
    ClassificationKind.PROMOTION: RULE_PROMOTION,
    ClassificationKind.TIME_LIMITED: RULE_TIME_LIMITED,
    ClassificationKind.BATCH: RULE_BATCH,
    ClassificationKind.SERVICE_TIER: RULE_SERVICE_TIER,
    ClassificationKind.TIME_WINDOW: RULE_TIME_WINDOW,
}
_KIND_ORDER = {kind: index for index, kind in enumerate(ClassificationKind)}
_CHARGE_ROLES = frozenset({CommercialRole.LIST, CommercialRole.EFFECTIVE})


def _occurrence(offer: Offer, occurrence_index: int) -> StateOccurrence:
    if not 0 <= occurrence_index < len(offer.occurrences):
        raise ValueError("the offer has no such occurrence")
    return offer.occurrences[occurrence_index]


def _require_offer_and_index(offer: object, occurrence_index: object) -> None:
    if type(offer) is not Offer:
        raise TypeError("offer must be an Offer")
    if type(occurrence_index) is not int:
        raise TypeError("occurrence_index must be int")


def _check_amounts(group: PriceGroup) -> None:
    """B18: a KNOWN amount must be a non-negative Decimal."""
    for component in group.components:
        if component.amount.state is ValueState.KNOWN:
            if type(component.amount.value) is not Decimal:
                raise TypeError("a KNOWN amount must be a Decimal")
            if component.amount.value < 0:
                raise ValueError("a KNOWN amount must not be negative")


def _check_boundaries(group: PriceGroup) -> None:
    """B18: a KNOWN time boundary must be a datetime."""
    restriction = group.applicability.time_restriction
    if restriction.kind is TimeRestrictionKind.BOUNDED:
        for boundary in (restriction.start, restriction.end):
            if boundary.state is ValueState.KNOWN and type(boundary.value) is not datetime:
                raise TypeError("a KNOWN time boundary must be a datetime")


def _component_pointer(group_index: int, component_index: int) -> str:
    return f"$.price_groups[{group_index}].components[{component_index}]"


def _attribute_pointer(group_index: int, name: str) -> str:
    return f"$.price_groups[{group_index}].applicability.{name}"


def _find(group: PriceGroup, dimension: Dimension, role: CommercialRole) -> tuple[int, PriceComponent] | None:
    for index, component in enumerate(group.components):
        if component.dimension == dimension and component.commercial_role is role:
            return index, component
    return None


def _is_known_text(value) -> bool:
    return value.state is ValueState.KNOWN and type(value.value) is str


def _normal_list(group_index: int, group: PriceGroup) -> list[str]:
    """B12: every LIST component whose amount is KNOWN."""
    return [_component_pointer(group_index, index) for index, component in enumerate(group.components)
            if component.commercial_role is CommercialRole.LIST and component.amount.state is ValueState.KNOWN]


def _discount(group_index: int, group: PriceGroup) -> list[str]:
    """B13: for some dimension, KNOWN effective below KNOWN list, in the same currency and unit."""
    pointers = []
    for dimension in {component.dimension for component in group.components}:
        listed = _find(group, dimension, CommercialRole.LIST)
        effective = _find(group, dimension, CommercialRole.EFFECTIVE)
        if listed is None or effective is None:
            continue
        pair = (listed[1], effective[1])
        for component in pair:
            if component.currency.state is ValueState.KNOWN and type(component.currency.value) is not str:
                raise TypeError("a KNOWN currency must be a str")
            if component.unit.state is ValueState.KNOWN and type(component.unit.value) is not BillingUnit:
                raise TypeError("a KNOWN unit must be a BillingUnit")
        if not all(component.amount.state is ValueState.KNOWN and component.currency.state is ValueState.KNOWN
                   and component.unit.state is ValueState.KNOWN for component in pair):
            continue
        if pair[0].currency.value != pair[1].currency.value or pair[0].unit.value != pair[1].unit.value:
            continue
        if pair[1].amount.value < pair[0].amount.value:
            pointers += [_component_pointer(group_index, listed[0]), _component_pointer(group_index, effective[0])]
    return pointers


def _time_limited(group: PriceGroup) -> bool:
    """B15: BOUNDED with a KNOWN end, and a start that is MISSING or KNOWN and before the end."""
    restriction = group.applicability.time_restriction
    if restriction.kind is not TimeRestrictionKind.BOUNDED or restriction.end.state is not ValueState.KNOWN:
        return False
    start = restriction.start
    if start.state is ValueState.MISSING:
        return True
    return start.state is ValueState.KNOWN and start.value < restriction.end.value


def _time_window(group: PriceGroup) -> bool:
    """B16: RECURRING, or BOUNDED with at least one boundary that is not MISSING."""
    restriction = group.applicability.time_restriction
    if restriction.kind is TimeRestrictionKind.RECURRING:
        return True
    return restriction.kind is TimeRestrictionKind.BOUNDED and any(
        boundary.state is not ValueState.MISSING for boundary in (restriction.start, restriction.end))


def _all_classifications(offer: Offer, occurrence_index: int, occurrence: StateOccurrence) -> list[Classification]:
    state = occurrence.state
    justification = (occurrence.evidence[-1],)
    found: list[tuple[ClassificationKind, int | None, list[str]]] = []
    for group_index, group in enumerate(state.price_groups):
        _check_amounts(group)
        _check_boundaries(group)
        applicability = group.applicability
        found.append((ClassificationKind.NORMAL_LIST, group_index, _normal_list(group_index, group)))
        found.append((ClassificationKind.DISCOUNT, group_index, _discount(group_index, group)))
        restriction_pointer = [_attribute_pointer(group_index, "time_restriction")]
        found.append((ClassificationKind.TIME_LIMITED, group_index,
                      restriction_pointer if _time_limited(group) else []))
        found.append((ClassificationKind.TIME_WINDOW, group_index,
                      restriction_pointer if _time_window(group) else []))
        mode, tier = applicability.execution_mode, applicability.service_tier
        if _is_known_text(mode) and mode.value == EXECUTION_MODE_BATCH:
            found.append((ClassificationKind.BATCH, group_index, [_attribute_pointer(group_index, "execution_mode")]))
        if _is_known_text(tier) and tier.value != SERVICE_TIER_STANDARD:
            found.append((ClassificationKind.SERVICE_TIER, group_index,
                          [_attribute_pointer(group_index, "service_tier")]))
    promotions = [f"$.program_references[{index}]" for index, item in enumerate(state.program_references)
                  if item.kind is ProgramReferenceKind.PROMOTION and item.established_meaning is True]
    found.append((ClassificationKind.PROMOTION, None, promotions))
    made = []
    for kind, group_index, pointers in found:
        if not pointers:
            continue
        rule = _RULE_OF[kind]
        made.append(Classification(kind, offer.offer_id, occurrence_index, group_index, rule.rule_id, rule.version,
                                   justification, tuple(sorted(set(pointers)))))
    made.sort(key=lambda item: (_KIND_ORDER[item.kind], -1 if item.group_index is None else item.group_index))
    return made


def classify_occurrence(offer: Offer, occurrence_index: int,
                        rules: tuple[ClassificationRule, ...]) -> tuple[Classification, ...]:
    """The classifications of one occurrence by the given rules, ordered by kind, then by group.
    Only the rules given are applied; their order does not matter."""
    _require_offer_and_index(offer, occurrence_index)
    if type(rules) is not tuple or any(type(rule) is not ClassificationRule for rule in rules):
        raise TypeError("rules must be a tuple of ClassificationRule")
    occurrence = _occurrence(offer, occurrence_index)
    for rule in rules:
        if rule not in RULES:
            raise ValueError(f"unknown classification rule: {rule.rule_id} version {rule.version}")
    if len(set(rules)) != len(rules):
        raise ValueError("a classification rule is given twice")
    enabled = set(rules)
    return tuple(item for item in _all_classifications(offer, occurrence_index, occurrence)
                 if _RULE_OF[item.kind] in enabled)


def _rate(group: PriceGroup, dimension: Dimension) -> PriceComponent | None:
    """A group's rate for a dimension: its EFFECTIVE component where it has one, else its LIST one."""
    for role in (CommercialRole.EFFECTIVE, CommercialRole.LIST):
        found = _find(group, dimension, role)
        if found is not None:
            return found[1]
    return None


def zero_rate_facts(offer: Offer, occurrence_index: int,
                    required_dimensions: tuple[Dimension, ...]) -> tuple[ZeroRateFact, ...]:
    """One AM-4 fact per price group with at least one KNOWN zero rate, in group order. The fact
    implies neither FREE nor any assurance."""
    _require_offer_and_index(offer, occurrence_index)
    if type(required_dimensions) is not tuple or any(type(item) is not Dimension for item in required_dimensions):
        raise TypeError("required_dimensions must be a tuple of Dimension")
    occurrence = _occurrence(offer, occurrence_index)
    if len(set(required_dimensions)) != len(required_dimensions):
        raise ValueError("required_dimensions must not repeat a dimension")
    required = set(required_dimensions)
    facts = []
    for group_index, group in enumerate(occurrence.state.price_groups):
        _check_amounts(group)
        dimensions = required | {component.dimension for component in group.components
                                 if component.commercial_role in _CHARGE_ROLES}
        zero, nonzero, unresolved = [], [], []
        for dimension in sorted(dimensions, key=dimension_sort_key):
            rate = _rate(group, dimension)
            if rate is not None and rate.amount.state is ValueState.KNOWN:
                (zero if rate.amount.value == 0 else nonzero).append(dimension)
            elif dimension in required:
                unresolved.append(dimension)
        if zero:
            facts.append(ZeroRateFact(offer.offer_id, occurrence_index, group_index, tuple(zero), tuple(nonzero),
                                      tuple(unresolved)))
    return tuple(facts)


def unresolved_program_facts(offer: Offer, occurrence_index: int) -> tuple[UnresolvedProgramFact, ...]:
    """One fact per program reference whose meaning is not established, in stored order. This only
    reports: the offer is not split and nothing is merged (AM-7 §5)."""
    _require_offer_and_index(offer, occurrence_index)
    occurrence = _occurrence(offer, occurrence_index)
    return tuple(UnresolvedProgramFact(offer.offer_id, occurrence_index, item.reference, item.kind)
                 for item in occurrence.state.program_references if item.established_meaning is not True)

"""Component comparison and savings qualification (Revision 2 §E.2–E.5; AM-10).

``compare_offer_component`` decides whether two named price components may be compared and,
only when they validly may, gives a direction, an exact difference and a percentage. It keeps
every reason it finds. ``qualify_savings`` applies the AM-10 §4 decision procedure to every
charge dimension in scope.

This module ranks no models, recommends no offer and never claims that one offer is cheaper
overall: a result speaks only of the components it names (§E.2). It is pure: ``now`` is always
a parameter and the ambient ``Decimal`` context is never read.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import (
    MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal, DecimalException, DivisionByZero, Inexact,
    InvalidOperation, Overflow, localcontext,
)

from model_price_watcher.detection import compare_component

from .canonical import encode_tagged, tag
from .identity import content_tree
from .interpret import evaluate_offer
from .model import (
    ASSUMPTION_OTHER_CHARGES_UNRESOLVED, ApplicabilityState, BillingUnit, CommercialRole, ComparisonCondition,
    ComparisonDirection, ComparisonReason, ComponentComparison, ComponentRef, Dimension, DimensionKind,
    FreshnessState, GroupRef, Offer, OfferState, PercentageStatus, Presence, PriceComponent, PriceGroup,
    SavingsQualifier, comparison_status,
)
from .temporal import evaluate_restriction, require_now
from .values import FieldClass, ValueState

ATTRIBUTES = ("execution_mode", "service_tier", "pricing_variant", "context_band", "region", "data_retention")

_ATTRIBUTE_CONDITIONS = dict(zip(ATTRIBUTES, (
    ComparisonCondition.EXECUTION_MODE_DIFFERS, ComparisonCondition.SERVICE_TIER_DIFFERS,
    ComparisonCondition.PRICING_VARIANT_DIFFERS, ComparisonCondition.CONTEXT_BAND_DIFFERS,
    ComparisonCondition.REGION_DIFFERS, ComparisonCondition.DATA_RETENTION_DIFFERS)))

_COLLECTION_CONDITIONS = {
    "conditions": ComparisonCondition.CONDITIONS_DIFFER,
    "eligibility": ComparisonCondition.ELIGIBILITY_DIFFERS,
    "usage_limits": ComparisonCondition.USAGE_LIMITS_DIFFER,
    "program_references": ComparisonCondition.PROGRAM_REFERENCES_DIFFER,
}

_RESTRICTION_REASONS = {
    ApplicabilityState.EXPIRED: ComparisonReason.NOT_APPLICABLE_NOW,
    ApplicabilityState.NOT_YET_APPLICABLE: ComparisonReason.NOT_APPLICABLE_NOW,
    ApplicabilityState.RESTRICTION_UNRESOLVED: ComparisonReason.RESTRICTION_UNRESOLVED,
    ApplicabilityState.SCHEDULE_UNEVALUATED: ComparisonReason.SCHEDULE_EVALUATION_DEFERRED,
}

_FRESHNESS_REASONS = {FreshnessState.STALE: ComparisonReason.STALE,
                      FreshnessState.UNVERIFIABLE: ComparisonReason.UNVERIFIABLE}

# detection.compare_component(previous=right, current=left): its direction is mapped by value (as in U5).
_DIRECTIONS = {"DECREASE": ComparisonDirection.LOWER, "UNCHANGED": ComparisonDirection.EQUAL,
               "INCREASE": ComparisonDirection.HIGHER}


def _require_type(name: str, value: object, kind: type) -> None:
    if type(value) is not kind:
        raise TypeError(f"{name} must be {kind.__name__}")


def _require_tuple_of(name: str, value: object, kind: type) -> None:
    if type(value) is not tuple or any(type(item) is not kind for item in value):
        raise TypeError(f"{name} must be a tuple of {kind.__name__}")


def _require_per_qualifier_types(name: str, value: object, kind: type) -> None:
    if type(value) is not tuple:
        raise TypeError(f"{name} must be a tuple of (SavingsQualifier, tuple) pairs")
    for entry in value:
        if type(entry) is not tuple or len(entry) != 2:
            raise TypeError(f"each entry of {name} must be a pair")
        _require_type(f"a key of {name}", entry[0], SavingsQualifier)
        _require_tuple_of(f"an entry of {name}", entry[1], kind)


def _require_requirements(name: str, value: tuple[str, ...]) -> None:
    if any(item not in ATTRIBUTES for item in value):
        raise ValueError(f"{name} must name applicability attributes: {', '.join(ATTRIBUTES)}")
    if len(set(value)) != len(value):
        raise ValueError(f"{name} must not repeat an attribute")


@dataclass(frozen=True)
class ComparisonRules:
    """A policy's static comparison rules (AM-10 §1), one entry per qualifier in declaration order."""

    required_dimensions: tuple[Dimension, ...]
    component_requirements: tuple[str, ...]
    qualifier_requirements: tuple[tuple[SavingsQualifier, tuple[str, ...]], ...]
    supported_scenarios: tuple[tuple[SavingsQualifier, tuple[ComparisonCondition, ...]], ...]

    def __post_init__(self) -> None:
        _require_tuple_of("required_dimensions", self.required_dimensions, Dimension)
        _require_tuple_of("component_requirements", self.component_requirements, str)
        _require_per_qualifier_types("qualifier_requirements", self.qualifier_requirements, str)
        _require_per_qualifier_types("supported_scenarios", self.supported_scenarios, ComparisonCondition)
        if not self.required_dimensions or len(set(self.required_dimensions)) != len(self.required_dimensions):
            raise ValueError("required_dimensions must name at least one dimension, each once")
        _require_requirements("component_requirements", self.component_requirements)
        for name in ("qualifier_requirements", "supported_scenarios"):
            entries = getattr(self, name)
            if tuple(key for key, _ in entries) != tuple(SavingsQualifier):
                raise ValueError(f"{name} must have one entry per qualifier, in declaration order")
        for _, requirements in self.qualifier_requirements:
            _require_requirements("qualifier_requirements", requirements)
        for _, scenarios in self.supported_scenarios:
            if len(set(scenarios)) != len(scenarios):
                raise ValueError("a supported scenario tuple must not repeat a condition")

    def requirements_for(self, qualifier: SavingsQualifier) -> tuple[str, ...]:
        return dict(self.qualifier_requirements)[qualifier]

    def scenarios_for(self, qualifier: SavingsQualifier) -> tuple[ComparisonCondition, ...]:
        return dict(self.supported_scenarios)[qualifier]


def uniform_rules(primary_scope: tuple[DimensionKind, ...], applicability_requirements: tuple[str, ...],
                  supported_scenarios: tuple[ComparisonCondition, ...]) -> ComparisonRules:
    """Rules from a policy's version 1 declarations: one requirement tuple and one scenario tuple
    used for component comparison and for every qualifier."""
    _require_tuple_of("primary_scope", primary_scope, DimensionKind)
    return ComparisonRules(
        tuple(Dimension(kind, None) for kind in primary_scope), applicability_requirements,
        tuple((qualifier, applicability_requirements) for qualifier in SavingsQualifier),
        tuple((qualifier, supported_scenarios) for qualifier in SavingsQualifier))


@dataclass(frozen=True)
class GroupSubject:
    """One price group of one occurrence of an offer, with its policy's comparison rules.
    ``group_index`` indexes ``state.price_groups`` in its stored (canonical) order."""

    offer: Offer
    occurrence_index: int
    group_index: int
    rules: ComparisonRules

    def __post_init__(self) -> None:
        _require_type("offer", self.offer, Offer)
        _require_type("occurrence_index", self.occurrence_index, int)
        _require_type("group_index", self.group_index, int)
        _require_type("rules", self.rules, ComparisonRules)
        if not 0 <= self.occurrence_index < len(self.offer.occurrences):
            raise ValueError("the offer has no such occurrence")
        if not 0 <= self.group_index < len(self.state.price_groups):
            raise ValueError("the occurrence's state has no such price group")

    @property
    def state(self) -> OfferState:
        return self.offer.occurrences[self.occurrence_index].state

    @property
    def group(self) -> PriceGroup:
        return self.state.price_groups[self.group_index]

    @property
    def ref(self) -> GroupRef:
        return GroupRef(self.offer.offer_id, self.occurrence_index, self.group_index)


def _find(group: PriceGroup, dimension: Dimension, role: CommercialRole) -> PriceComponent | None:
    for component in group.components:
        if component.dimension == dimension and component.commercial_role is role:
            return component
    return None


def _check_kinds(component: PriceComponent | None) -> None:
    """K24: a KNOWN value of the wrong kind is a programming error, whatever else is found."""
    if component is None:
        return
    if component.amount.state is ValueState.KNOWN:
        if type(component.amount.value) is not Decimal:
            raise TypeError("a KNOWN amount must be a Decimal")
        if component.amount.value < 0:
            raise ValueError("a KNOWN amount must not be negative")
    if component.currency.state is ValueState.KNOWN and type(component.currency.value) is not str:
        raise TypeError("a KNOWN currency must be a str")
    if component.unit.state is ValueState.KNOWN and type(component.unit.value) is not BillingUnit:
        raise TypeError("a KNOWN unit must be a BillingUnit")


def _same_known(first, second) -> bool:
    return encode_tagged(tag(first)) == encode_tagged(tag(second))


def _time_reasons(subject: GroupSubject, now: datetime) -> set[ComparisonReason]:
    reasons = set()
    offer = subject.offer
    if offer.presence is not Presence.PRESENT or subject.occurrence_index != len(offer.occurrences) - 1:
        reasons.add(ComparisonReason.NOT_CURRENT)
    else:
        freshness = evaluate_offer(offer, now).freshness.state
        if freshness in _FRESHNESS_REASONS:
            reasons.add(_FRESHNESS_REASONS[freshness])
    state = evaluate_restriction(subject.group.applicability.time_restriction, now)
    if state in _RESTRICTION_REASONS:
        reasons.add(_RESTRICTION_REASONS[state])
    return reasons


def _resolved(name: str, item) -> bool:
    if name == "conditions":
        return item.value.state is ValueState.KNOWN
    if name == "eligibility":
        return item.audience.state is ValueState.KNOWN
    if name == "usage_limits":
        return item.limit.state is ValueState.KNOWN and item.period.state is ValueState.KNOWN
    return item.established_meaning is True


def _content(state: OfferState, name: str) -> str:
    """The commercial content of one offer-wide collection, without provenance (K22)."""
    collections = dict(price_groups=(), conditions=(), eligibility=(), usage_limits=(), program_references=(),
                       uninterpreted=())
    collections[name] = getattr(state, name)
    return encode_tagged(content_tree(**collections))


def _lcm(first: int, second: int) -> int:
    larger, smaller = first, second
    while smaller:
        larger, smaller = smaller, larger % smaller
    return first // larger * second


def _scaling_context() -> Context:
    return Context(prec=MAX_PREC, rounding=ROUND_HALF_EVEN, Emax=MAX_EMAX, Emin=MIN_EMIN, capitals=1, clamp=0,
                   flags=[], traps=[InvalidOperation, DivisionByZero, Overflow])


def _delta_context() -> Context:
    return Context(prec=34, rounding=ROUND_HALF_EVEN, Emax=MAX_EMAX, Emin=MIN_EMIN, capitals=1, clamp=0,
                   flags=[], traps=[InvalidOperation, DivisionByZero, Overflow, Inexact])


def _compare(left: GroupSubject, right: GroupSubject, left_dimension: Dimension, left_role: CommercialRole,
             right_dimension: Dimension, right_role: CommercialRole, now: datetime,
             required: frozenset[str]) -> ComponentComparison:
    """K18 to K25, with the given required applicability attributes. Every check runs."""
    reasons: set[ComparisonReason] = set()
    conditions: set[ComparisonCondition] = set()
    if left_dimension != right_dimension:
        reasons.add(ComparisonReason.DIMENSION_MISMATCH)
    if not left.offer.model_ref.same_model(right.offer.model_ref):
        reasons.add(ComparisonReason.MODEL_EQUIVALENCE_UNRESOLVED)

    components = (_find(left.group, left_dimension, left_role), _find(right.group, right_dimension, right_role))
    for component in components:
        _check_kinds(component)
    for component in components:
        if component is None:
            reasons.add(ComparisonReason.VALUE_NOT_REPRESENTED)
        elif component.amount.state is not ValueState.KNOWN:
            reasons.add(ComparisonReason["VALUE_" + component.amount.state.name])
    first, second = components
    if first is not None and second is not None:
        if first.currency.state is not ValueState.KNOWN or second.currency.state is not ValueState.KNOWN:
            reasons.add(ComparisonReason.CURRENCY_UNKNOWN)
        elif first.currency.value != second.currency.value:
            reasons.add(ComparisonReason.CURRENCY_MISMATCH)
        if first.unit.state is not ValueState.KNOWN or second.unit.state is not ValueState.KNOWN:
            reasons.add(ComparisonReason.UNIT_UNKNOWN)
        elif first.unit.value.kind != second.unit.value.kind:
            reasons.add(ComparisonReason.UNIT_KIND_MISMATCH)

    left_applies, right_applies = left.group.applicability, right.group.applicability
    for name in ATTRIBUTES:
        mine, theirs = getattr(left_applies, name), getattr(right_applies, name)
        if mine.state is ValueState.KNOWN and theirs.state is ValueState.KNOWN:
            if not _same_known(mine.value, theirs.value):
                conditions.add(_ATTRIBUTE_CONDITIONS[name])
        elif name in required or not (mine.state is ValueState.NOT_REPRESENTED
                                      and theirs.state is ValueState.NOT_REPRESENTED):
            reasons.add(ComparisonReason.APPLICABILITY_UNRESOLVED)

    reasons |= _time_reasons(left, now) | _time_reasons(right, now)
    if not _same_known(left_applies.time_restriction, right_applies.time_restriction):
        conditions.add(ComparisonCondition.TIME_WINDOW_DIFFERS)

    if CommercialRole.REFERENCE_CLAIM in (left_role, right_role):
        reasons.add(ComparisonReason.REFERENCE_CLAIM_ROLE)
    elif left_role is not right_role:
        conditions.add(ComparisonCondition.ROLE_DIFFERS)

    for name, condition in _COLLECTION_CONDITIONS.items():
        if _content(left.state, name) == _content(right.state, name):
            continue
        items = getattr(left.state, name) + getattr(right.state, name)
        if all(_resolved(name, item) for item in items):
            conditions.add(condition)
        else:
            reasons.add(ComparisonReason.CONTEXT_UNRESOLVED)

    fields = left.state.uninterpreted + right.state.uninterpreted
    if any(field.field_class is FieldClass.TERMS_POSSIBLE for field in fields):
        reasons.add(ComparisonReason.TERMS_UNRESOLVED)
    charges = any(field.field_class is FieldClass.CHARGE_POSSIBLE for field in fields)
    assumptions = (ASSUMPTION_OTHER_CHARGES_UNRESOLVED,) if charges else ()

    direction = delta = percentage = percentage_status = None
    if not reasons:
        quantity = _lcm(first.unit.value.quantity, second.unit.value.quantity)
        try:
            with localcontext(_scaling_context()):
                current = first.amount.value * (quantity // first.unit.value.quantity)
                previous = second.amount.value * (quantity // second.unit.value.quantity)
        except DecimalException:
            reasons.add(ComparisonReason.UNIT_SCALING_OUT_OF_RANGE)
        else:
            change = compare_component(previous=previous, current=current)
            direction = _DIRECTIONS[change.direction.value]
            percentage = change.percentage
            percentage_status = PercentageStatus[change.percentage_status.value]
            try:
                with localcontext(_delta_context()):
                    delta = previous - current
            except DecimalException:
                delta = None

    ordered_reasons = tuple(reason for reason in ComparisonReason if reason in reasons)
    ordered_conditions = tuple(condition for condition in ComparisonCondition if condition in conditions)
    return ComponentComparison(
        ComponentRef(left.ref, left_dimension, left_role), ComponentRef(right.ref, right_dimension, right_role),
        comparison_status(ordered_reasons, ordered_conditions), ordered_reasons, ordered_conditions, assumptions,
        direction, delta, percentage, percentage_status, now)


def compare_offer_component(left: GroupSubject, right: GroupSubject, *, left_dimension: Dimension,
                            left_role: CommercialRole, right_dimension: Dimension, right_role: CommercialRole,
                            now: datetime) -> ComponentComparison:
    """Compare one named component of ``left`` with one of ``right`` at ``now`` (§C.11, §E.2).
    The required applicability attributes are the union of both sides' component requirements."""
    _require_type("left", left, GroupSubject)
    _require_type("right", right, GroupSubject)
    _require_type("left_dimension", left_dimension, Dimension)
    _require_type("right_dimension", right_dimension, Dimension)
    _require_type("left_role", left_role, CommercialRole)
    _require_type("right_role", right_role, CommercialRole)
    require_now(now)
    required = frozenset(left.rules.component_requirements) | frozenset(right.rules.component_requirements)
    return _compare(left, right, left_dimension, left_role, right_dimension, right_role, now, required)

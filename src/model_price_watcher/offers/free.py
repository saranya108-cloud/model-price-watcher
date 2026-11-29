"""FREE discovery (Gate 1b normative amendment 1, AM-1 to AM-6, AM-15 §2–§4, AM-16).

``/free`` is a discovery view, not a certification that an offering can never generate a charge.
``assess_free`` decides, for each price group of one occurrence of an offer, whether it is FREE,
with what assurance and with which warnings; the assessment does not depend on the time of
evaluation. ``free_discovery`` says whether an assessment is currently discoverable, from the facts
of one evaluation, and ``free_deal_reason`` maps that to what FREE may contribute to a deal. Nothing
here produces a saving, a percentage or a paid price after expiry.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .model import (
    BillingScope, ChargeScope, Classification, ClassificationKind, CommercialRole, Dimension, FreeAssessment,
    FreeAssurance, FreeBasisKind, FreeDealReason, FreeDiscovery, FreeWarning, FreeWarningCode, FreshnessState,
    Offer, OfferEvaluation, OfferState, Presence, PriceComponent, PriceGroup, TimeRestrictionKind, assurance_under,
    dimension_sort_key,
)
from .registry import ClassificationRule
from .temporal import is_applicable
from .values import ValueState

RULE_FREE = ClassificationRule("cls.free.discovery", 1)

_WARNING_RANK = {code: index for index, code in enumerate(FreeWarningCode)}
_DEAL_REASONS = {FreeAssurance.VERIFIED: FreeDealReason.FREE_VERIFIED,
                 FreeAssurance.QUALIFIED: FreeDealReason.FREE_QUALIFIED}
# The warnings whose depends_on is unresolved (C28).
_UNRESOLVED_CODES = frozenset({FreeWarningCode.ADDITIONAL_CHARGES_UNRESOLVED, FreeWarningCode.USAGE_LIMIT_UNKNOWN,
                               FreeWarningCode.OVERAGE_CHARGES_UNKNOWN, FreeWarningCode.PRICING_SCOPE_INCOMPLETE})


def _require_type(name: str, value: object, kind: type) -> None:
    if type(value) is not kind:
        raise TypeError(f"{name} must be {kind.__name__}")


def _require_tuple_of(name: str, value: object, kind: type) -> None:
    if type(value) is not tuple or any(type(item) is not kind for item in value):
        raise TypeError(f"{name} must be a tuple of {kind.__name__}")


def _require_nonblank(name: str, value: str) -> None:
    if not value.strip():
        raise ValueError(f"{name} must be nonblank")


@dataclass(frozen=True)
class OverageRule:
    """A reviewed policy rule: beyond a usage limit with this metric, this dimension is charged."""

    limit_metric: str
    dimension: Dimension

    def __post_init__(self) -> None:
        _require_type("limit_metric", self.limit_metric, str)
        _require_type("dimension", self.dimension, Dimension)
        _require_nonblank("limit_metric", self.limit_metric)


@dataclass(frozen=True)
class FreeRules:
    """A policy's FREE declarations (AM-3 §1–§3), passed in by the caller."""

    primary_scope: tuple[Dimension, ...]
    billing_scope: BillingScope
    required_dimensions: tuple[Dimension, ...]
    overage: tuple[OverageRule, ...]
    rate_modifier_paths: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_tuple_of("primary_scope", self.primary_scope, Dimension)
        _require_type("billing_scope", self.billing_scope, BillingScope)
        _require_tuple_of("required_dimensions", self.required_dimensions, Dimension)
        _require_tuple_of("overage", self.overage, OverageRule)
        _require_tuple_of("rate_modifier_paths", self.rate_modifier_paths, str)
        if not self.primary_scope:
            raise ValueError("primary_scope must not be empty")
        for name in ("primary_scope", "required_dimensions"):
            value = getattr(self, name)
            if len(set(value)) != len(value):
                raise ValueError(f"{name} must not repeat a dimension")
        overage = [rule.dimension for rule in self.overage]
        if len(set(overage)) != len(overage):
            raise ValueError("two overage rules name one dimension")
        if set(overage) & (set(self.primary_scope) | set(self.required_dimensions)):
            raise ValueError("an overage dimension is neither primary nor required")
        if any(not path.strip() for path in self.rate_modifier_paths) \
                or len(set(self.rate_modifier_paths)) != len(self.rate_modifier_paths):
            raise ValueError("rate_modifier_paths must be nonblank and distinct")


def _check_state(state: OfferState) -> None:
    """C15: a KNOWN value of the wrong kind is a programming error, wherever it is in the state."""
    for group in state.price_groups:
        for component in group.components:
            if component.amount.state is ValueState.KNOWN:
                if type(component.amount.value) is not Decimal:
                    raise TypeError("a KNOWN amount must be a Decimal")
                if component.amount.value < 0:
                    raise ValueError("a KNOWN amount must not be negative")
        restriction = group.applicability.time_restriction
        if restriction.kind is TimeRestrictionKind.BOUNDED:
            for boundary in (restriction.start, restriction.end):
                if boundary.state is ValueState.KNOWN and type(boundary.value) is not datetime:
                    raise TypeError("a KNOWN time boundary must be a datetime")
    for limit in state.usage_limits:
        if limit.limit.state is ValueState.KNOWN:
            if type(limit.limit.value) is not Decimal:
                raise TypeError("a KNOWN usage-limit quantity must be a Decimal")
            if limit.limit.value < 0:
                raise ValueError("a KNOWN usage-limit quantity must not be negative")


def _rate(group: PriceGroup, dimension: Dimension) -> tuple[int, PriceComponent] | None:
    """The group's rate: its EFFECTIVE component for the dimension where it has one, else its LIST one."""
    for role in (CommercialRole.EFFECTIVE, CommercialRole.LIST):
        for index, component in enumerate(group.components):
            if component.dimension == dimension and component.commercial_role is role:
                return index, component
    return None


def _in_scope(path: str, scope: BillingScope) -> bool:
    """C18: inside the root means the root itself, or the root followed by '.' or '['."""
    root = scope.root
    return root is None or path == root or path.startswith(root + ".") or path.startswith(root + "[")


def _warning(code: FreeWarningCode, cap: FreeAssurance | None, depends_on, dimensions=(), charge_scope=None,
             amount=None, scope_code=None) -> FreeWarning:
    return FreeWarning(code, cap, tuple(sorted(set(depends_on))), tuple(dimensions), charge_scope, amount,
                       scope_code)


def _time(group_pointer: str, group: PriceGroup) -> tuple[list[FreeWarning], str | None]:
    """C26: the time warnings of the free group, or the pointer of an unresolved restriction."""
    restriction = group.applicability.time_restriction
    pointer = group_pointer + ".applicability.time_restriction"
    if restriction.kind is TimeRestrictionKind.RECURRING:
        return [_warning(FreeWarningCode.SCHEDULE_EVALUATION_DEFERRED, FreeAssurance.QUALIFIED, (pointer,))], None
    if restriction.kind is TimeRestrictionKind.RESTRICTION_UNRESOLVED:
        return [], pointer
    if restriction.kind is not TimeRestrictionKind.BOUNDED:
        return [], None
    start, end = restriction.start, restriction.end
    if any(boundary.state not in (ValueState.KNOWN, ValueState.MISSING) for boundary in (start, end)):
        return [], pointer
    if start.state is ValueState.KNOWN and end.state is ValueState.KNOWN and end.value <= start.value:
        return [], pointer
    warnings = []
    if end.state is ValueState.KNOWN:
        warnings.append(_warning(FreeWarningCode.TEMPORARY_FREE, FreeAssurance.QUALIFIED, (pointer,)))
    if start.state is ValueState.KNOWN:
        warnings.append(_warning(FreeWarningCode.TIME_WINDOW_RESTRICTED, FreeAssurance.QUALIFIED, (pointer,)))
    return warnings, None


def _assess_group(offer: Offer, occurrence_index: int, state: OfferState, group_index: int, group: PriceGroup,
                  rules: FreeRules, justification) -> FreeAssessment | None:
    group_pointer = f"$.price_groups[{group_index}]"

    def pointer_of(found) -> str:
        return group_pointer if found is None else f"{group_pointer}.components[{found[0]}]"

    basis = []
    for dimension in rules.primary_scope:                                          # step 1
        found = _rate(group, dimension)
        if found is None or found[1].amount.state is not ValueState.KNOWN or found[1].amount.value != 0:
            return None
        basis.append(pointer_of(found))
    paths = set(rules.rate_modifier_paths)                                          # step 3 (b)
    if any(item.field_path in paths for item in state.uninterpreted):
        return None

    warnings: list[FreeWarning] = []
    in_scope = [f"$.uninterpreted[{index}]" for index, item in enumerate(state.uninterpreted)
                if _in_scope(item.field_path, rules.billing_scope)]
    if in_scope:
        warnings.append(_warning(FreeWarningCode.ADDITIONAL_CHARGES_UNRESOLVED, FreeAssurance.POSSIBLE, in_scope))

    overage = {rule.dimension: rule for rule in rules.overage}
    dimensions = (set(rules.primary_scope) | set(rules.required_dimensions) | set(overage)
                  | {component.dimension for component in group.components
                     if component.commercial_role in (CommercialRole.LIST, CommercialRole.EFFECTIVE)})
    zero, incomplete = [], []
    for dimension in sorted(dimensions, key=dimension_sort_key):
        found = _rate(group, dimension)
        pointer = pointer_of(found)
        known = found is not None and found[1].amount.state is ValueState.KNOWN
        rule = overage.get(dimension)
        matching = [] if rule is None else [(index, item) for index, item in enumerate(state.usage_limits)
                                            if item.metric == rule.limit_metric]
        allowance_known = bool(matching) and all(item.limit.state is ValueState.KNOWN for _, item in matching)
        if known and found[1].amount.value == 0:
            zero.append((dimension, pointer))
        elif known:
            scope = ChargeScope.BEYOND_ALLOWANCE if allowance_known else ChargeScope.WITHIN_FREE_SCOPE
            cap = FreeAssurance.QUALIFIED if allowance_known else FreeAssurance.POSSIBLE
            warnings.append(_warning(FreeWarningCode.KNOWN_ADDITIONAL_CHARGE, cap, (pointer,), (dimension,), scope,
                                     found[1].amount.value))
        elif rule is not None:
            cap = FreeAssurance.QUALIFIED if allowance_known else FreeAssurance.POSSIBLE
            warnings.append(_warning(FreeWarningCode.OVERAGE_CHARGES_UNKNOWN, cap,
                                     [pointer] + [f"$.usage_limits[{index}]" for index, _ in matching], (dimension,)))
        else:
            incomplete.append((dimension, pointer))
    if not rules.billing_scope.complete:
        warnings.append(_warning(FreeWarningCode.PARTIAL_ZERO_RATE_ONLY, FreeAssurance.POSSIBLE,
                                 [pointer for _, pointer in zero], [dimension for dimension, _ in zero],
                                 scope_code=rules.billing_scope.label_code))
    if incomplete:
        warnings.append(_warning(FreeWarningCode.PRICING_SCOPE_INCOMPLETE, FreeAssurance.POSSIBLE,
                                 [pointer for _, pointer in incomplete], [dimension for dimension, _ in incomplete]))

    limits = state.usage_limits                                                     # C25
    for index, item in enumerate(limits):
        if item.limit.state is ValueState.KNOWN:
            warnings.append(_warning(FreeWarningCode.USAGE_LIMITED, FreeAssurance.QUALIFIED,
                                     (f"$.usage_limits[{index}]",)))
    unknown_limits = ["$.usage_limits"] if not limits else (
        [f"$.usage_limits[{index}].limit" for index, item in enumerate(limits)
         if item.limit.state is not ValueState.KNOWN]
        + [f"$.usage_limits[{index}].period" for index, item in enumerate(limits)
           if item.period.state is not ValueState.KNOWN])
    if unknown_limits:
        warnings.append(_warning(FreeWarningCode.USAGE_LIMIT_UNKNOWN, None, unknown_limits))

    time_warnings, unresolved_time = _time(group_pointer, group)                   # C26
    warnings += time_warnings

    unresolved = set()
    if state.eligibility:                                                           # C27
        warnings.append(_warning(FreeWarningCode.ELIGIBILITY_RESTRICTED, FreeAssurance.QUALIFIED,
                                 [f"$.eligibility[{index}]" for index in range(len(state.eligibility))]))
        unresolved |= {f"$.eligibility[{index}].audience" for index, item in enumerate(state.eligibility)
                       if item.audience.state is not ValueState.KNOWN}

    for item in warnings:                                                           # C28
        if item.code in _UNRESOLVED_CODES:
            unresolved |= set(item.depends_on)
    if unresolved_time is not None:
        unresolved.add(unresolved_time)

    ordered = tuple(sorted(warnings, key=lambda item: (_WARNING_RANK[item.code], item.depends_on,
                                                       tuple(dimension_sort_key(d) for d in item.dimensions))))
    return FreeAssessment(offer.offer_id, occurrence_index, group_index, FreeBasisKind.ZERO_PRIMARY_RATES,
                          tuple(sorted(set(basis))), rules.billing_scope, assurance_under(ordered), ordered,
                          tuple(sorted(unresolved)), RULE_FREE.rule_id, RULE_FREE.version, justification)


def assess_free(offer: Offer, occurrence_index: int, rules: FreeRules) -> tuple[FreeAssessment, ...]:
    """One FREE assessment per qualifying price group of the occurrence, in group order (AM-3)."""
    _require_type("offer", offer, Offer)
    _require_type("occurrence_index", occurrence_index, int)
    _require_type("rules", rules, FreeRules)
    if not 0 <= occurrence_index < len(offer.occurrences):
        raise ValueError("the offer has no such occurrence")
    occurrence = offer.occurrences[occurrence_index]
    state = occurrence.state
    _check_state(state)
    justification = (occurrence.evidence[-1],)
    found = (_assess_group(offer, occurrence_index, state, index, group, rules, justification)
             for index, group in enumerate(state.price_groups))
    return tuple(item for item in found if item is not None)


def free_classification(assessment: FreeAssessment) -> Classification:
    """The FREE classification beside one assessment: it rests on the assessment's own group."""
    _require_type("assessment", assessment, FreeAssessment)
    return Classification(ClassificationKind.FREE, assessment.offer_id, assessment.occurrence_index,
                          assessment.group_index, assessment.rule_id, assessment.rule_version,
                          assessment.justification, assessment.basis_components)


def free_discovery(offer: Offer, assessment: FreeAssessment, evaluation: OfferEvaluation) -> FreeDiscovery:
    """Whether an assessment is currently discoverable, from the facts of one evaluation (AM-5 §8).
    Only the free group's own applicability counts; another active group never makes it discoverable."""
    _require_type("offer", offer, Offer)
    _require_type("assessment", assessment, FreeAssessment)
    _require_type("evaluation", evaluation, OfferEvaluation)
    if assessment.offer_id != offer.offer_id or evaluation.offer_id != offer.offer_id:
        raise ValueError("the assessment and the evaluation must be about this offer")
    if evaluation.presence is not offer.presence:
        raise ValueError("the evaluation's presence is not the offer's")
    if not 0 <= assessment.occurrence_index < len(offer.occurrences):
        raise ValueError("the offer has no such occurrence")
    groups = offer.occurrences[assessment.occurrence_index].state.price_groups
    if not 0 <= assessment.group_index < len(groups):
        raise ValueError("the occurrence has no such price group")
    names = (offer.offer_id, assessment.occurrence_index, assessment.group_index)
    if offer.presence is not Presence.PRESENT or assessment.occurrence_index != len(offer.occurrences) - 1:
        return FreeDiscovery(*names, None, None, False)
    if len(evaluation.group_states) != len(groups):
        raise ValueError("the evaluation must have one state per price group")
    state = evaluation.group_states[assessment.group_index]
    freshness = evaluation.freshness
    return FreeDiscovery(*names, state, freshness,
                         freshness.state is FreshnessState.FRESH and is_applicable(state))


def free_deal_reason(assessment: FreeAssessment, discovery: FreeDiscovery) -> FreeDealReason | None:
    """AM-16: what a currently discoverable FREE group may contribute to a deal. POSSIBLE gives nothing."""
    _require_type("assessment", assessment, FreeAssessment)
    _require_type("discovery", discovery, FreeDiscovery)
    if (assessment.offer_id, assessment.occurrence_index, assessment.group_index) != \
            (discovery.offer_id, discovery.occurrence_index, discovery.group_index):
        raise ValueError("the assessment and the discovery must name the same offer, occurrence and group")
    if not discovery.current_discoverable:
        return None
    return _DEAL_REASONS.get(assessment.assurance)

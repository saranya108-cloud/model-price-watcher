"""The closed, static policy registry of Gate 1b (Revision 2 §D.3, §D.6; AM-7 §2, §7; AM-14 §1–§2).

Declarations only: no policy code, no storage reads. The manifest is validated
when it is built and again whenever it is used. There is no runtime
registration, plugin or entry point.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from decimal import Decimal

from model_price_watcher.acquisition import OPENROUTER_CATALOG_URL
from model_price_watcher.providers.cheaper_inference import SOURCE_METADATA, SOURCE_URL, STREAM_ID, V1_SOURCE_METADATA

from .canonical import Tagged, canonical_number, digest
from .model import DiscriminatorKind, ProductDiscriminator, SnapshotInconsistencyReason, UnsupportedSourceReason
from .values import PolicyRef


class RegistryError(RuntimeError):
    """An invalid declaration or manifest (G2). Distinct from ``contracts.RegistryError``."""


class VariableRule(enum.Enum):
    """How a declared variable metadata field is validated after recognition (G6)."""

    ROW_COUNT = "row_count"


class PolicyPosture(enum.Enum):
    """Whether a policy interprets prices or only retains evidence (G11)."""

    INTERPRETING = "interpreting"
    EVIDENCE_ONLY = "evidence_only"


# ---------------------------------------------------------------------------
# Field checks. Every failure, of type or of value, is a RegistryError (G2).

def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RegistryError(message)


def _require_nonblank(name: str, value: object) -> None:
    _require(type(value) is str and bool(value.strip()), f"{name} must be a nonblank str")


def _require_exact(name: str, value: object, kind: type) -> None:
    _require(type(value) is kind, f"{name} must be a {kind.__name__}")


def _require_tuple_of(name: str, value: object, kind: type) -> None:
    _require(type(value) is tuple and all(type(item) is kind for item in value),
             f"{name} must be a tuple of {kind.__name__}")


def _require_str_pairs(name: str, value: object) -> None:
    _require(type(value) is tuple and all(
        type(pair) is tuple and len(pair) == 2 and type(pair[0]) is str and type(pair[1]) is str
        for pair in value), f"{name} must be a tuple of (str, str) pairs")


def _require_distinct(name: str, items: list) -> None:
    _require(len(set(items)) == len(items), f"{name} must be unique")


# ---------------------------------------------------------------------------
# Record checks, shared by each record's __post_init__ and by validate_manifest.

def _check_variable_field(field: VariableField) -> None:
    _require_nonblank("variable field key", field.key)
    _require_exact("variable field rule", field.rule, VariableRule)


def _check_emission(emission: DiscriminatorEmission) -> None:
    _require_exact("emission kind", emission.kind, DiscriminatorKind)
    _require_nonblank("source_field_path", emission.source_field_path)
    _require_nonblank("selection_semantics_ref", emission.selection_semantics_ref)
    _require_str_pairs("value_mapping", emission.value_mapping)
    _require(bool(emission.value_mapping), "value_mapping must not be empty")
    _require_distinct("value_mapping sources", [source for source, _ in emission.value_mapping])
    for _, value in emission.value_mapping:
        _require(bool(value.strip()) and "\x00" not in value,
                 "a mapped discriminator value must be nonblank and NUL-free")


def _check_policy(policy: PolicyDeclaration) -> None:
    _require_exact("policy ref", policy.ref, PolicyRef)
    _require_exact("policy posture", policy.posture, PolicyPosture)
    _require_tuple_of("discriminator_kinds", policy.discriminator_kinds, DiscriminatorKind)
    _require_distinct("discriminator_kinds", list(policy.discriminator_kinds))
    _require_tuple_of("emissions", policy.emissions, DiscriminatorEmission)
    for emission in policy.emissions:
        _check_emission(emission)
    emitted = [emission.kind for emission in policy.emissions]
    _require_distinct("emission kinds", emitted)
    _require(set(emitted) == set(policy.discriminator_kinds),
             "every declared discriminator kind needs exactly one emission contract (AM-7 §2)")


def _check_binding(binding: SourceBinding) -> None:
    _require_nonblank("binding_id", binding.binding_id)
    _require_nonblank("provider", binding.provider)
    _require_nonblank("location", binding.location)
    _require_str_pairs("fixed_metadata", binding.fixed_metadata)
    _require(bool(binding.fixed_metadata), "a binding needs at least one fixed metadata field (G17)")
    fixed_keys = [key for key, _ in binding.fixed_metadata]
    for key in fixed_keys:
        _require_nonblank("fixed metadata key", key)
    _require_distinct("fixed metadata keys", fixed_keys)
    _require_tuple_of("variable_fields", binding.variable_fields, VariableField)
    for field in binding.variable_fields:
        _check_variable_field(field)
    variable_keys = [field.key for field in binding.variable_fields]
    _require_distinct("variable field keys", variable_keys)
    _require(not set(variable_keys) & set(fixed_keys), "a variable field must not repeat a fixed key")
    _require_exact("binding policy", binding.policy, PolicyRef)


def _check_rule(rule: ClassificationRule) -> None:
    _require_nonblank("rule_id", rule.rule_id)
    _require(type(rule.version) is int and rule.version >= 1, "rule version must be an int >= 1")


# ---------------------------------------------------------------------------
# Declaration records.

@dataclass(frozen=True)
class VariableField:
    key: str
    rule: VariableRule

    def __post_init__(self) -> None:
        _check_variable_field(self)


@dataclass(frozen=True)
class DiscriminatorEmission:
    """AM-7 §2: the static contract under which a policy may emit one discriminator kind."""

    kind: DiscriminatorKind
    source_field_path: str
    selection_semantics_ref: str
    value_mapping: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        _check_emission(self)


@dataclass(frozen=True)
class PolicyDeclaration:
    ref: PolicyRef
    posture: PolicyPosture
    discriminator_kinds: tuple[DiscriminatorKind, ...]
    emissions: tuple[DiscriminatorEmission, ...]

    def __post_init__(self) -> None:
        _check_policy(self)


@dataclass(frozen=True)
class SourceBinding:
    binding_id: str
    provider: str
    location: str
    fixed_metadata: tuple[tuple[str, str], ...]
    variable_fields: tuple[VariableField, ...]
    policy: PolicyRef

    def __post_init__(self) -> None:
        _check_binding(self)

    def _key_set(self) -> frozenset[str]:
        return frozenset(key for key, _ in self.fixed_metadata) | frozenset(f.key for f in self.variable_fields)


@dataclass(frozen=True)
class ClassificationRule:
    rule_id: str
    version: int

    def __post_init__(self) -> None:
        _check_rule(self)


@dataclass(frozen=True)
class Manifest:
    """G1: bindings, policy declarations and the classification-rule manifest."""

    bindings: tuple[SourceBinding, ...]
    policies: tuple[PolicyDeclaration, ...]
    classification_rules: tuple[ClassificationRule, ...]

    def __post_init__(self) -> None:
        validate_manifest(self)


def _overlap(first: SourceBinding, second: SourceBinding) -> bool:
    """G4: two bindings overlap unless some snapshot could match one and not the other."""
    if (first.provider, first.location, first._key_set()) != (second.provider, second.location, second._key_set()):
        return False
    first_fixed, second_fixed = dict(first.fixed_metadata), dict(second.fixed_metadata)
    if first_fixed.keys() != second_fixed.keys():
        return True
    return first_fixed == second_fixed


def validate_manifest(manifest: Manifest) -> None:
    """Re-check every declaration rule on the whole tree; raise RegistryError on any fault."""
    _require_exact("manifest", manifest, Manifest)
    _require_tuple_of("bindings", manifest.bindings, SourceBinding)
    _require_tuple_of("policies", manifest.policies, PolicyDeclaration)
    _require_tuple_of("classification_rules", manifest.classification_rules, ClassificationRule)
    for binding in manifest.bindings:
        _check_binding(binding)
    for policy in manifest.policies:
        _check_policy(policy)
    for rule in manifest.classification_rules:
        _check_rule(rule)

    _require_distinct("binding_id", [b.binding_id for b in manifest.bindings])
    _require_distinct("policy_id", [p.ref.policy_id for p in manifest.policies])
    _require_distinct("rule_id", [r.rule_id for r in manifest.classification_rules])
    declared = {p.ref for p in manifest.policies}
    bound = {b.policy for b in manifest.bindings}
    _require(bound <= declared, "every binding must name a declared policy")
    _require(declared <= bound, "every declared policy must be named by a binding")
    bindings = manifest.bindings
    for index, first in enumerate(bindings):
        for second in bindings[index + 1:]:
            _require(not _overlap(first, second),
                     f"bindings {first.binding_id!r} and {second.binding_id!r} overlap")


def declaration_for(manifest: Manifest, ref: PolicyRef) -> PolicyDeclaration:
    """The declaration whose ref equals ``ref``; RegistryError if there is none."""
    validate_manifest(manifest)
    for policy in manifest.policies:
        if policy.ref == ref:
            return policy
    raise RegistryError(f"no policy declaration for {ref!r}")


# ---------------------------------------------------------------------------
# Source recognition (AM-14 §1) and variable validation (AM-14 §2).

class RecognitionOutcome(enum.Enum):
    RECOGNIZED = "recognized"
    UNSUPPORTED_SOURCE = "unsupported_source"
    SNAPSHOT_INCONSISTENT = "snapshot_inconsistent"


@dataclass(frozen=True)
class SourceRecognition:
    outcome: RecognitionOutcome
    binding: SourceBinding | None
    unsupported_reason: UnsupportedSourceReason | None
    inconsistency_reason: SnapshotInconsistencyReason | None

    def __post_init__(self) -> None:
        if type(self.outcome) is not RecognitionOutcome:
            raise TypeError("outcome must be a RecognitionOutcome")
        if self.binding is not None and type(self.binding) is not SourceBinding:
            raise TypeError("binding must be a SourceBinding or None")
        if self.unsupported_reason is not None and type(self.unsupported_reason) is not UnsupportedSourceReason:
            raise TypeError("unsupported_reason must be an UnsupportedSourceReason or None")
        if (self.inconsistency_reason is not None
                and type(self.inconsistency_reason) is not SnapshotInconsistencyReason):
            raise TypeError("inconsistency_reason must be a SnapshotInconsistencyReason or None")
        has_binding = self.binding is not None
        has_unsupported = self.unsupported_reason is not None
        has_inconsistency = self.inconsistency_reason is not None
        expected = {
            RecognitionOutcome.RECOGNIZED: (True, False, False),
            RecognitionOutcome.UNSUPPORTED_SOURCE: (False, True, False),
            RecognitionOutcome.SNAPSHOT_INCONSISTENT: (True, False, True),
        }[self.outcome]
        if (has_binding, has_unsupported, has_inconsistency) != expected:
            raise ValueError(f"inconsistent {self.outcome.name} recognition")


def _keys_match(binding: SourceBinding, metadata: dict) -> bool:
    if not all(type(key) is str for key in metadata):
        return False
    return frozenset(metadata) == binding._key_set()


def _fixed_values_match(binding: SourceBinding, metadata: dict) -> bool:
    for key, expected in binding.fixed_metadata:
        value = metadata[key]
        if type(value) is not str or value != expected:
            return False
    return True


def _check_row_count(value: object, row_count: int) -> SnapshotInconsistencyReason | None:
    """G7: integrality and equality from the digits alone, independent of any Decimal context."""
    if type(value) is int:
        if value < 0:
            return SnapshotInconsistencyReason.TOTAL_COUNT_INVALID
        return None if value == row_count else SnapshotInconsistencyReason.TOTAL_COUNT_MISMATCH
    if type(value) is not Decimal:
        return SnapshotInconsistencyReason.TOTAL_COUNT_INVALID
    sign, digits, exponent = value.as_tuple()
    if type(exponent) is not int:                                   # NaN, sNaN, Infinity
        return SnapshotInconsistencyReason.TOTAL_COUNT_INVALID
    if exponent < 0:                                                # slices clamp when -exponent > len(digits)
        if any(digits[exponent:]):
            return SnapshotInconsistencyReason.TOTAL_COUNT_INVALID   # fractional
        digits, exponent = digits[:exponent], 0
    leading = 0
    while leading < len(digits) and digits[leading] == 0:
        leading += 1
    digits = digits[leading:]
    if not digits:                                                  # zero, including -0
        return None if row_count == 0 else SnapshotInconsistencyReason.TOTAL_COUNT_MISMATCH
    if sign:
        return SnapshotInconsistencyReason.TOTAL_COUNT_INVALID
    if len(digits) + exponent != len(str(row_count)):
        return SnapshotInconsistencyReason.TOTAL_COUNT_MISMATCH
    count = int("".join(str(digit) for digit in digits)) * 10 ** exponent
    return None if count == row_count else SnapshotInconsistencyReason.TOTAL_COUNT_MISMATCH


def recognize_source(manifest: Manifest, *, provider: str, location: str, metadata: dict,
                     row_count: int) -> SourceRecognition:
    """Recognize a snapshot's source in the AM-14 §1 order, then validate its variable metadata."""
    if type(manifest) is not Manifest:
        raise TypeError("manifest must be a Manifest")
    validate_manifest(manifest)
    if type(provider) is not str:
        raise TypeError("provider must be str")
    if type(location) is not str:
        raise TypeError("location must be str")
    if type(metadata) is not dict:
        raise TypeError("metadata must be a dict")
    if type(row_count) is not int:
        raise TypeError("row_count must be int")
    if row_count < 0:
        raise ValueError("row_count must be >= 0")

    steps = (
        (lambda b: b.provider == provider, UnsupportedSourceReason.UNKNOWN_PROVIDER),
        (lambda b: b.location == location, UnsupportedSourceReason.LOCATION_MISMATCH),
        (lambda b: _keys_match(b, metadata), UnsupportedSourceReason.KEY_SET_MISMATCH),
        (lambda b: _fixed_values_match(b, metadata), UnsupportedSourceReason.CONTRACT_VALUE_MISMATCH),
    )
    candidates = manifest.bindings
    for keep, reason in steps:
        candidates = tuple(b for b in candidates if keep(b))
        if not candidates:
            return SourceRecognition(RecognitionOutcome.UNSUPPORTED_SOURCE, None, reason, None)
    if len(candidates) != 1:
        raise RegistryError("more than one binding recognized the source")
    (binding,) = candidates

    for field in binding.variable_fields:
        if field.rule is VariableRule.ROW_COUNT:
            problem = _check_row_count(metadata[field.key], row_count)
            if problem is not None:
                return SourceRecognition(RecognitionOutcome.SNAPSHOT_INCONSISTENT, binding, None, problem)
    return SourceRecognition(RecognitionOutcome.RECOGNIZED, binding, None, None)


# ---------------------------------------------------------------------------
# Runtime enforcement of discriminator emission contracts (AM-7 §2; OI-13).

class DiscriminatorEmissionError(RuntimeError):
    """A policy emitted a discriminator outside its declared contract (G10). A programming
    error that propagates; deliberately not a RegistryError."""


def _emission_for(policy: object, kind: object) -> DiscriminatorEmission:
    if type(policy) is not PolicyDeclaration:
        raise TypeError("policy must be a PolicyDeclaration")
    if type(kind) is not DiscriminatorKind:
        raise TypeError("kind must be a DiscriminatorKind")
    _check_policy(policy)
    for emission in policy.emissions:
        if emission.kind is kind:
            return emission
    raise DiscriminatorEmissionError(f"{policy.ref!r} declares no emission contract for {kind.name}")


def emit_discriminator(policy: PolicyDeclaration, kind: DiscriminatorKind,
                       source_value: object) -> ProductDiscriminator:
    """The only way a policy builds a discriminator: map an exact source string through its contract."""
    emission = _emission_for(policy, kind)
    if type(source_value) is str:
        for source, value in emission.value_mapping:
            if source == source_value:
                return ProductDiscriminator(kind, value)
    raise DiscriminatorEmissionError(
        f"source value {source_value!r} is outside the {kind.name} mapping of {policy.ref!r}")


def require_declared_discriminator(policy: PolicyDeclaration,
                                   discriminator: ProductDiscriminator | None) -> None:
    """Raise DiscriminatorEmissionError unless ``discriminator`` is None or a mapped value of ``policy``."""
    if type(policy) is not PolicyDeclaration:
        raise TypeError("policy must be a PolicyDeclaration")
    if discriminator is None:
        _check_policy(policy)
        return
    if type(discriminator) is not ProductDiscriminator:
        raise TypeError("discriminator must be a ProductDiscriminator or None")
    emission = _emission_for(policy, discriminator.kind)
    if discriminator.value not in {value for _, value in emission.value_mapping}:
        raise DiscriminatorEmissionError(
            f"{discriminator!r} is not a declared {discriminator.kind.name} value of {policy.ref!r}")


# ---------------------------------------------------------------------------
# manifest_digest (§D.6; AM-8 §1, prefix mpw-manifest-v1). Every collection is
# sorted, so declaration order never affects the digest (G13).

def _s(text: str) -> Tagged:
    return ("s", text)


def _d(number: int) -> Tagged:
    return ("d", canonical_number(number))


def _e(member: enum.Enum) -> Tagged:
    return ("e", member.name)


def _a(*items: Tagged) -> Tagged:
    return ("a", tuple(items))


def _binding_tree(binding: SourceBinding) -> Tagged:
    fixed = _a(*(_a(_s(key), _s(value)) for key, value in sorted(binding.fixed_metadata)))
    variable = _a(*(_a(_s(f.key), _e(f.rule)) for f in sorted(binding.variable_fields, key=lambda f: f.key)))
    policy = _a(_s(binding.policy.policy_id), _d(binding.policy.version))
    return _a(_s(binding.binding_id), _s(binding.provider), _s(binding.location), fixed, variable, policy)


def _emission_tree(emission: DiscriminatorEmission) -> Tagged:
    mapping = _a(*(_a(_s(source), _s(value)) for source, value in sorted(emission.value_mapping)))
    return _a(_e(emission.kind), _s(emission.source_field_path), _s(emission.selection_semantics_ref), mapping)


def _policy_tree(policy: PolicyDeclaration) -> Tagged:
    kinds = _a(*(_e(kind) for kind in sorted(policy.discriminator_kinds, key=lambda k: k.name)))
    emissions = _a(*(_emission_tree(e) for e in sorted(policy.emissions, key=lambda e: e.kind.name)))
    return _a(_s(policy.ref.policy_id), _d(policy.ref.version), _e(policy.posture), kinds, emissions)


def manifest_tree(manifest: Manifest) -> Tagged:
    """The canonical tagged tree of ``manifest``, in the Task 4 layout."""
    validate_manifest(manifest)
    bindings = _a(*(_binding_tree(b) for b in sorted(manifest.bindings, key=lambda b: b.binding_id)))
    policies = _a(*(_policy_tree(p) for p in sorted(manifest.policies, key=lambda p: p.ref.policy_id)))
    rules = _a(*(_a(_s(r.rule_id), _d(r.version))
                 for r in sorted(manifest.classification_rules, key=lambda r: r.rule_id)))
    return _a(bindings, policies, rules)


def manifest_digest(manifest: Manifest) -> str:
    return digest("mpw-manifest-v1", manifest_tree(manifest))


# ---------------------------------------------------------------------------
# The production manifest (§D.3). Zero emission contracts (AM-7 §7; OI-14) and every
# classification rule that has code (AM-1 §5), written out here because ``classify`` and
# ``free`` import this module; a test pins them against ``classify.RULES + (RULE_FREE,)``.

OPENROUTER_ACQUISITION_CONTRACT = "openrouter-models-v1"   # G14: pinned against acquisition._CONTRACT by test

_OPENROUTER = PolicyRef("mpw-offers-openrouter", 1)
_CI_V1 = PolicyRef("mpw-offers-ci-v1", 1)
_CI_V2 = PolicyRef("mpw-offers-ci-v2", 1)

POLICY_MANIFEST: Manifest = Manifest(
    bindings=(
        SourceBinding("openrouter.api.v1", "openrouter", OPENROUTER_CATALOG_URL,
                      (("acquisition_contract", OPENROUTER_ACQUISITION_CONTRACT),),
                      (VariableField("total_count", VariableRule.ROW_COUNT),), _OPENROUTER),
        SourceBinding("ci.public.v1", STREAM_ID, SOURCE_URL, tuple(sorted(V1_SOURCE_METADATA.items())), (), _CI_V1),
        SourceBinding("ci.public.v2", STREAM_ID, SOURCE_URL, tuple(sorted(SOURCE_METADATA.items())), (), _CI_V2),
    ),
    policies=(
        PolicyDeclaration(_OPENROUTER, PolicyPosture.INTERPRETING, (), ()),
        PolicyDeclaration(_CI_V1, PolicyPosture.INTERPRETING, (), ()),
        PolicyDeclaration(_CI_V2, PolicyPosture.EVIDENCE_ONLY, (), ()),
    ),
    classification_rules=(
        ClassificationRule("cls.normal_list", 1),
        ClassificationRule("cls.discount.list_effective", 1),
        ClassificationRule("cls.promotion.established", 1),
        ClassificationRule("cls.time_limited", 1),
        ClassificationRule("cls.batch", 1),
        ClassificationRule("cls.service_tier", 1),
        ClassificationRule("cls.time_window", 1),
        ClassificationRule("cls.free.discovery", 1),
    ),
)

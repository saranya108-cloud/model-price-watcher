"""The closed, static policy registry of Gate 1b (Revision 2 §D.3, §D.6; AM-7 §2, §7; AM-14 §1–§2).

Declarations only: no policy code, no storage reads. The manifest is validated
when it is built and again whenever it is used. There is no runtime
registration, plugin or entry point.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from .model import DiscriminatorKind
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

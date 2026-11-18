"""Value states (Revision 2 §C.0, AM-9) and provenance records (§C.1, §C.13).

A ``Value`` is one record shape for every state (D1): fields that a state does
not use are None. Build values through the module-level constructors.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime


class ValueState(enum.Enum):
    KNOWN = "known"
    MISSING = "missing"
    NULL = "null"
    MALFORMED = "malformed"
    UNSUPPORTED = "unsupported"
    UNINTERPRETED = "uninterpreted"
    UNKNOWN = "unknown"
    NOT_REPRESENTED = "not_represented"
    NOT_PUBLISHED = "not_published"
    UNAVAILABLE = "unavailable"
    NOT_APPLICABLE = "not_applicable"
    CONFLICT = "conflict"


class FieldClass(enum.Enum):
    CHARGE_POSSIBLE = "charge_possible"
    TERMS_POSSIBLE = "terms_possible"


def _require_str(name: str, value: object) -> None:
    if type(value) is not str:
        raise TypeError(f"{name} must be str")


def _require_nonblank(name: str, value: object) -> None:
    _require_str(name, value)
    if not value.strip():
        raise ValueError(f"{name} must be nonblank")


def _require_optional_str(name: str, value: object) -> None:
    if value is not None:
        _require_str(name, value)


def _require_aware(name: str, value: object) -> None:
    if type(value) is not datetime:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


@dataclass(frozen=True)
class Value:
    state: ValueState
    value: object
    raw: str | None
    pointer: str | None
    field_class: FieldClass | None
    reason: str | None

    def __post_init__(self) -> None:
        if type(self.state) is not ValueState:
            raise TypeError("state must be a ValueState")
        if self.state is ValueState.CONFLICT:
            raise ValueError("CONFLICT is reserved: multi-source merging is deferred")
        if self.state is ValueState.KNOWN:
            if self.value is None:
                raise ValueError("a KNOWN value must not be None")
            if type(self.value) is float:
                raise TypeError("a KNOWN value must never be a float")
            if isinstance(self.value, datetime) and (
                    self.value.tzinfo is None or self.value.utcoffset() is None):
                raise ValueError("a KNOWN datetime must be timezone-aware")
            try:
                hash(self.value)
            except TypeError as error:
                raise TypeError("a KNOWN value must be immutable (hashable)") from error
        elif self.value is not None:
            raise ValueError(f"a {self.state.name} value carries no value")
        uses_raw = self.state in (ValueState.MALFORMED, ValueState.UNSUPPORTED)
        uses_pointer = self.state is ValueState.UNINTERPRETED
        uses_reason = self.state is ValueState.UNKNOWN
        if uses_raw:
            _require_str("raw", self.raw)
        elif self.raw is not None:
            raise ValueError(f"a {self.state.name} value carries no raw text")
        if uses_pointer:
            _require_str("pointer", self.pointer)
            if type(self.field_class) is not FieldClass:
                raise TypeError("field_class must be a FieldClass")
        elif self.pointer is not None or self.field_class is not None:
            raise ValueError(f"a {self.state.name} value carries no pointer or field class")
        if uses_reason:
            _require_nonblank("reason", self.reason)
        elif self.reason is not None:
            raise ValueError(f"a {self.state.name} value carries no reason")

    @property
    def is_known(self) -> bool:
        return self.state is ValueState.KNOWN

    def require_known(self) -> object:
        if not self.is_known:
            raise ValueError(f"value is {self.state.name}, not KNOWN")
        return self.value


def known(value: object) -> Value:
    return Value(ValueState.KNOWN, value, None, None, None, None)


def missing() -> Value:
    return Value(ValueState.MISSING, None, None, None, None, None)


def null() -> Value:
    return Value(ValueState.NULL, None, None, None, None, None)


def malformed(raw: str) -> Value:
    return Value(ValueState.MALFORMED, None, raw, None, None, None)


def unsupported(raw: str) -> Value:
    return Value(ValueState.UNSUPPORTED, None, raw, None, None, None)


def uninterpreted(pointer: str, field_class: FieldClass = FieldClass.TERMS_POSSIBLE) -> Value:
    return Value(ValueState.UNINTERPRETED, None, None, pointer, field_class, None)


def unknown(reason: str) -> Value:
    return Value(ValueState.UNKNOWN, None, None, None, None, reason)


def not_represented() -> Value:
    return Value(ValueState.NOT_REPRESENTED, None, None, None, None, None)


def not_published() -> Value:
    return Value(ValueState.NOT_PUBLISHED, None, None, None, None, None)


def unavailable() -> Value:
    return Value(ValueState.UNAVAILABLE, None, None, None, None, None)


def not_applicable() -> Value:
    return Value(ValueState.NOT_APPLICABLE, None, None, None, None, None)


class EvidenceKind(enum.Enum):
    FEED_OBSERVATION = "feed_observation"
    CURATED = "curated"


@dataclass(frozen=True)
class EvidenceRef:
    kind: EvidenceKind
    snapshot_id: int | None
    offering_id: str | None
    snapshot_provider: str | None
    source_location: str
    source_contract: str | None
    field_path: str
    observed_at: datetime | None

    def __post_init__(self) -> None:
        if type(self.kind) is not EvidenceKind:
            raise TypeError("kind must be an EvidenceKind")
        if self.kind is EvidenceKind.CURATED:
            raise ValueError("curated evidence is not implemented in Gate 1b")
        if type(self.snapshot_id) is not int:
            raise ValueError("feed evidence requires an int snapshot_id")
        if self.offering_id is None or self.snapshot_provider is None:
            raise ValueError("feed evidence requires offering_id and snapshot_provider")
        _require_str("offering_id", self.offering_id)
        _require_str("snapshot_provider", self.snapshot_provider)
        _require_str("source_location", self.source_location)
        _require_optional_str("source_contract", self.source_contract)
        _require_str("field_path", self.field_path)
        _require_aware("observed_at", self.observed_at)


class OriginKind(enum.Enum):
    SOURCE_DECLARED = "source_declared"
    DERIVED = "derived"


@dataclass(frozen=True)
class Origin:
    kind: OriginKind
    transform: str | None

    def __post_init__(self) -> None:
        if type(self.kind) is not OriginKind:
            raise TypeError("kind must be an OriginKind")
        if self.kind is OriginKind.DERIVED:
            if self.transform is None:
                raise ValueError("a DERIVED origin requires a transform")
            _require_nonblank("transform", self.transform)
        elif self.transform is not None:
            raise ValueError("a SOURCE_DECLARED origin carries no transform")


@dataclass(frozen=True)
class PolicyRef:
    policy_id: str
    version: int

    def __post_init__(self) -> None:
        _require_nonblank("policy_id", self.policy_id)
        if type(self.version) is not int:
            raise TypeError("policy version must be int")
        if self.version < 1:
            raise ValueError("policy version must be positive")


@dataclass(frozen=True)
class ProvenanceRecord:
    evidence: tuple[EvidenceRef, ...]
    origin: Origin
    policy: PolicyRef
    source_policy: str | None
    rule_id: str | None
    assumptions: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.evidence) is not tuple or any(type(ref) is not EvidenceRef for ref in self.evidence):
            raise TypeError("evidence must be a tuple of EvidenceRef")
        if type(self.origin) is not Origin:
            raise TypeError("origin must be an Origin")
        if type(self.policy) is not PolicyRef:
            raise TypeError("policy must be a PolicyRef")
        _require_optional_str("source_policy", self.source_policy)
        _require_optional_str("rule_id", self.rule_id)
        if type(self.assumptions) is not tuple or any(type(item) is not str for item in self.assumptions):
            raise TypeError("assumptions must be a tuple of str")

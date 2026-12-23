"""Offer identity (AM-7 §1) and commercial-content digest (AM-8 §3)."""

from __future__ import annotations

from .canonical import PreTagged, Tagged, digest, encode_tagged, tag
from .model import (
    Condition, Eligibility, OfferKey, OfferState, PriceComponent, PriceGroup, ProgramReference,
    UninterpretedField, UsageLimit,
)
from .values import FieldClass

OFFER_ID_PREFIX = "mpwo1:"


def identity_tree(key: OfferKey) -> Tagged:
    """``[scheme, seller, channel, catalog_id, discriminator]`` with the discriminator
    as ``["a", [["e", KIND], ["s", value]]]`` or ``["n"]`` (D2). Built by hand, not
    from the dataclass record form."""
    if type(key) is not OfferKey:
        raise TypeError("identity_tree requires an OfferKey")
    discriminator = key.product_discriminator
    if discriminator is None:
        encoded = ("n",)
    else:
        encoded = ("a", (("e", discriminator.kind.name), ("s", discriminator.value)))
    return ("a", (
        ("s", key.scheme),
        ("s", key.seller_id),
        ("s", key.commercial_channel_id),
        ("s", key.exact_provider_catalog_id),
        encoded,
    ))


def offer_id(key: OfferKey) -> str:
    return OFFER_ID_PREFIX + digest("mpw-identity-v1", identity_tree(key))


def _tuple_of(name: str, value: object, kind: type) -> tuple:
    if type(value) is not tuple or any(type(item) is not kind for item in value):
        raise TypeError(f"{name} must be a tuple of {kind.__name__}")
    return value


def _ordered(items: tuple, primary) -> list:
    """Sort by the D10 key, with the item's encoded text as a deterministic tiebreak."""
    return sorted(items, key=lambda item: (primary(item[0]), encode_tagged(item[1])))


def _component_tree(component: PriceComponent) -> Tagged:
    return ("a", (tag(component.dimension), tag(component.commercial_role), tag(component.amount),
                  tag(component.currency), tag(component.unit)))


def _component_key(component: PriceComponent) -> tuple:
    return (component.dimension.kind.name, component.dimension.other or "",
            component.commercial_role.name)


def _require_unique(name: str, keys: list) -> None:
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate {name} in offer state")


def _group_pairs(price_groups: tuple, *, canonicalize: bool) -> list:
    """Keep the D10 component order and its tagged trees together for both projections."""
    groups = []
    for group in _tuple_of("price_groups", price_groups, PriceGroup):
        pairs = [(c, _component_tree(c)) for c in group.components]
        ordered = _ordered(pairs, _component_key)
        if canonicalize:
            group = PriceGroup(group.applicability, tuple(c for c, _ in ordered))
        components = ("a", tuple(tree for _, tree in ordered))
        tree = ("a", (tag(group.applicability), components))
        groups.append((group, tree))
    return groups


def _parts(groups, conditions, eligibility, usage_limits, program_references, uninterpreted):
    """Each collection as (item, tree) pairs in canonical order (D10)."""
    conds = [(c, ("a", (("s", c.name), tag(c.value))))
             for c in _tuple_of("conditions", conditions, Condition)]
    elig = [(e, ("a", (tag(e.audience), ("a", tuple(("s", r) for r in sorted(e.requirements))))))
            for e in _tuple_of("eligibility", eligibility, Eligibility)]
    limits = [(u, ("a", (("s", u.metric), tag(u.limit), tag(u.period))))
              for u in _tuple_of("usage_limits", usage_limits, UsageLimit)]
    refs = [(p, ("a", (("s", p.reference), tag(p.kind), ("b", p.established_meaning))))
            for p in _tuple_of("program_references", program_references, ProgramReference)]
    fields = [(f, ("a", (("s", f.field_path), tag(f.field_class), f.tagged_value.tree)))
              for f in _tuple_of("uninterpreted", uninterpreted, UninterpretedField)]
    return (
        _ordered(groups, lambda g: encode_tagged(tag(g.applicability))),
        _ordered(conds, lambda c: c.name),
        _ordered(elig, lambda e: ""),
        _ordered(limits, lambda u: ""),
        _ordered(refs, lambda p: (p.reference, p.kind.name)),
        _ordered(fields, lambda f: f.field_path),
    )


def canonical_collections(price_groups, conditions, eligibility, usage_limits,
                          program_references, uninterpreted) -> tuple:
    """The six collections in canonical order (components and requirements sorted too).
    Raises ValueError for contradictory duplicates: a (dimension, role) twice in one
    group, a condition name, an uninterpreted field_path, or an applicability twice."""
    for group in _tuple_of("price_groups", price_groups, PriceGroup):
        _require_unique("component (dimension, role)",
                        [_component_key(c) for c in group.components])
    _require_unique("price group applicability",
                    [encode_tagged(tag(g.applicability)) for g in price_groups])
    _require_unique("condition name",
                    [c.name for c in _tuple_of("conditions", conditions, Condition)])
    _require_unique("uninterpreted field_path",
                    [f.field_path for f in _tuple_of("uninterpreted", uninterpreted, UninterpretedField)])
    groups = _group_pairs(price_groups, canonicalize=True)
    eligibility = tuple(Eligibility(e.audience, tuple(sorted(e.requirements)))
                        for e in _tuple_of("eligibility", eligibility, Eligibility))
    parts = _parts(groups, conditions, eligibility, usage_limits, program_references,
                   uninterpreted)
    return tuple(tuple(item for item, _ in part) for part in parts)


def content_tree(*, price_groups, conditions, eligibility, usage_limits, program_references,
                 uninterpreted) -> Tagged:
    """The AM-8 §3 commercial-content projection in the D10 layout. Provenance,
    offer_id, evidence refs, policy identifiers and rule_id never enter it."""
    groups = _group_pairs(price_groups, canonicalize=False)
    parts = _parts(groups, conditions, eligibility, usage_limits, program_references,
                   uninterpreted)
    return ("a", tuple(("a", tuple(tree for _, tree in part)) for part in parts))


def content_digest(*, price_groups, conditions, eligibility, usage_limits, program_references,
                   uninterpreted) -> str:
    return digest("mpw-content-v1", content_tree(
        price_groups=price_groups, conditions=conditions, eligibility=eligibility,
        usage_limits=usage_limits, program_references=program_references,
        uninterpreted=uninterpreted))


def build_offer_state(offer_id: str, *, price_groups=(), conditions=(), eligibility=(),
                      usage_limits=(), program_references=(), uninterpreted=()) -> OfferState:
    """The supported OfferState constructor: stores every collection in canonical order."""
    ordered = canonical_collections(price_groups, conditions, eligibility, usage_limits,
                                    program_references, uninterpreted)
    return OfferState(
        offer_id, *ordered,
        content_digest=content_digest(
            price_groups=ordered[0], conditions=ordered[1], eligibility=ordered[2],
            usage_limits=ordered[3], program_references=ordered[4], uninterpreted=ordered[5]))

def uninterpreted_field(field_path: str, retained: object,
                        field_class: FieldClass = FieldClass.TERMS_POSSIBLE) -> UninterpretedField:
    """Tag ``retained`` now, so later changes to the caller's object never reach the field."""
    return UninterpretedField(field_path, field_class, PreTagged(tag(retained)))

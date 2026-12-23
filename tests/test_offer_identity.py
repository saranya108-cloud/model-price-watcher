"""Gate 1b U1: offer key, offer_id (C.4, AM-7 §1) and content_digest (AM-8 §3)."""

import dataclasses
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from model_price_watcher.offers import identity
from model_price_watcher.offers.canonical import encode_tagged
from model_price_watcher.offers.identity import (
    build_offer_state, content_digest, content_tree, identity_tree, offer_id, uninterpreted_field,
)
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, BillingUnit, CommercialRole, Condition, Dimension,
    DimensionKind, DiscriminatorKind, Eligibility, ModelRef, OfferKey, OfferState, PriceComponent,
    PriceGroup, ProductDiscriminator, ProgramReference, ProgramReferenceKind, TimeRestriction,
    TimeRestrictionKind, UsageLimit,
)
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord,
    known, missing,
)

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)


def key(seller, channel, catalog_id, discriminator=None):
    return OfferKey(IDENTITY_SCHEME, seller, channel, catalog_id, discriminator)


class OfferIdGoldenTests(unittest.TestCase):          # OI-9
    GOLDEN = {
        ("openrouter", "openrouter.api", "example/model"):
            "mpwo1:d39c1d59972b0555f06bca2585ef24a5b1f55e1438ba57929d46483fca9fce30",
        ("openrouter", "openrouter.api", "example/model:free"):
            "mpwo1:99033b265b29aed9d74c1f825a7fb9b9807bfa491ef2b25337697077e86fa637",
        ("openrouter", "openrouter.api", "Example/Model"):
            "mpwo1:d26665bcb74516471d82087386d4809b59b2d31c0396337e58993597057c3c6f",
        ("cheaper_inference", "cheaper_inference.api", "example/model"):
            "mpwo1:63407570997e244642dcb186435c52efe5e7185b867d9fa755347215c6f27f9f",
    }

    def test_golden_ids(self):
        for parts, expected in self.GOLDEN.items():
            with self.subTest(parts=parts):
                self.assertEqual(offer_id(key(*parts)), expected)

    def test_identity_text(self):
        self.assertEqual(encode_tagged(identity_tree(key("openrouter", "openrouter.api", "example/model"))),
            '["a",[["s","mpw-offer-identity-v1"],["s","openrouter"],["s","openrouter.api"],["s","example/model"],["n"]]]')

    def test_discriminators_split_identity(self):   # OI-7 at encoding level
        flex = key("fictional", "fictional.api", "m", ProductDiscriminator(DiscriminatorKind.SERVICE_TIER_PRODUCT, "flex"))
        prio = key("fictional", "fictional.api", "m", ProductDiscriminator(DiscriminatorKind.SERVICE_TIER_PRODUCT, "priority"))
        self.assertEqual(offer_id(flex), "mpwo1:625a9dcc3984e425c7b1b70488cbed3bc4679dbefd9fa4e3ca31834fb9b783e4")
        self.assertEqual(offer_id(prio), "mpwo1:f8a2bee6249f8b9f9862613d78dc1dd2ed4836415adaf93bca65b50bb6e1aca3")

    def test_discriminator_encoding(self):          # D2
        flex = key("fictional", "fictional.api", "m", ProductDiscriminator(DiscriminatorKind.SERVICE_TIER_PRODUCT, "flex"))
        self.assertTrue(encode_tagged(identity_tree(flex)).endswith(
            ',["a",[["e","SERVICE_TIER_PRODUCT"],["s","flex"]]]]]'))


class OfferIdentityRuleTests(unittest.TestCase):
    def test_key_has_no_policy_snapshot_time_or_rule_fields(self):   # OI-9, OI-10, OI-12
        self.assertEqual([f.name for f in dataclasses.fields(OfferKey)],
            ["scheme", "seller_id", "commercial_channel_id", "exact_provider_catalog_id", "product_discriminator"])
        self.assertEqual([f.name for f in dataclasses.fields(ProductDiscriminator)], ["kind", "value"])

    def test_missing_discriminator_is_null_not_a_default(self):      # OI-11
        text = encode_tagged(identity_tree(key("openrouter", "openrouter.api", "x")))
        self.assertTrue(text.endswith(',["n"]]]'))
        for word in ("standard", "global", "realtime", "default"):
            self.assertNotIn(word, text)

    def test_exact_ids_are_distinct(self):
        ids = {offer_id(key("openrouter", "openrouter.api", c))
               for c in ("x", "x:free", "X", "x ", "é", "é")}
        self.assertEqual(len(ids), 6)

    def test_identity_text_is_stored_unchanged(self):
        self.assertEqual(key("openrouter", "openrouter.api", " X:Free ").exact_provider_catalog_id, " X:Free ")

    def test_rejects_bad_identity_text(self):
        for bad in ("", "   ", "a\x00b"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    key("openrouter", "openrouter.api", bad)
        with self.assertRaises(TypeError):
            key("openrouter", "openrouter.api", 5)
        with self.assertRaises(ValueError):
            OfferKey("other-scheme", "s", "c", "m", None)
        for bad in ("", "a\x00b"):
            with self.assertRaises(ValueError):
                ProductDiscriminator(DiscriminatorKind.ROUTE_PRODUCT, bad)
        with self.assertRaises(TypeError):
            ProductDiscriminator("ROUTE_PRODUCT", "x")
        with self.assertRaises(TypeError):
            key("openrouter", "openrouter.api", "x", ("ROUTE_PRODUCT", "x"))

    def test_same_model_is_exact_three_field_equality(self):
        a = ModelRef("openrouter", "openrouter.api", "x", known("Display A"))
        self.assertTrue(a.same_model(ModelRef("openrouter", "openrouter.api", "x", missing())))
        self.assertFalse(a.same_model(ModelRef("openrouter", "openrouter.api", "x:free", missing())))
        self.assertFalse(a.same_model(ModelRef("cheaper_inference", "cheaper_inference.api", "x", missing())))


def provenance(snapshot_id=1, observed_at=NOW, policy_version=1, rule_id="r1"):
    ref = EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot_id, "example/model:free", "openrouter",
                      "https://openrouter.ai/api/v1/models", "openrouter-models-v1", "$.pricing", observed_at)
    return ProvenanceRecord((ref,), Origin(OriginKind.SOURCE_DECLARED, None),
                            PolicyRef("mpw-offers-openrouter", policy_version), None, rule_id, ())


def component(kind, amount, prov):
    return PriceComponent(Dimension(kind, None), CommercialRole.LIST, known(Decimal(amount)),
                          known("USD"), known(BillingUnit("token", 1000000)), prov)


def zero_state(prov, *, restriction=None, request="0", order=("in", "out")):
    comps = {"in": component(DimensionKind.INPUT_TOKENS, "0", prov),
             "out": component(DimensionKind.OUTPUT_TOKENS, "0", prov)}
    appl = Applicability.unrepresented()
    if restriction is not None:
        appl = dataclasses.replace(appl, time_restriction=restriction)
    return build_offer_state("mpwo1:" + "0" * 64,
        price_groups=(PriceGroup(appl, tuple(comps[k] for k in order)),),
        uninterpreted=(uninterpreted_field("$.pricing.request", request),))


class ContentDigestTests(unittest.TestCase):
    A = "de672693a4993bb3a0b60959c9cb9e55ae708e8034646e52030dce0389831c60"

    def test_golden(self):
        self.assertEqual(zero_state(provenance()).content_digest, self.A)

    def test_same_content_at_other_time_snapshot_policy_rule(self):          # PF-14, first half
        later = provenance(snapshot_id=99, observed_at=NOW + timedelta(days=3), policy_version=7, rule_id="r9")
        self.assertEqual(zero_state(later).content_digest, self.A)

    def test_independent_of_offer_id_and_input_order(self):
        self.assertEqual(zero_state(provenance(), order=("out", "in")).content_digest, self.A)
        state = build_offer_state("mpwo1:" + "f" * 64,
                                  price_groups=zero_state(provenance()).price_groups,
                                  uninterpreted=zero_state(provenance()).uninterpreted)
        self.assertEqual(state.content_digest, self.A)

    def test_zero_string_vs_zero_number_in_uninterpreted_value(self):         # PF-8
        self.assertEqual(zero_state(provenance(), request=0).content_digest,
                         "070abf0ebf84cf43af71836e50624d7b09850c11f2548f20cef90d5b04fc924b")

    def test_other_distinguished_pairs(self):                                 # PF-9 to PF-11
        for left, right in [(False, "false"), (None, ""), ({}, [])]:
            with self.subTest(left=left, right=right):
                self.assertNotEqual(zero_state(provenance(), request=left).content_digest,
                                    zero_state(provenance(), request=right).content_digest)

    def test_declared_validity_boundary_changes_digest(self):                 # PF-14, second half
        end = known(datetime(2026, 12, 1, tzinfo=timezone.utc))
        bounded = TimeRestriction.bounded(missing(), end, missing())
        self.assertEqual(zero_state(provenance(), restriction=bounded).content_digest,
                         "c7460220ff1a7c1b141d038fa476c6239dec89054fe74f6387c2a8519c249e40")

    def test_price_change_changes_digest(self):
        prov = provenance()
        changed = build_offer_state("mpwo1:" + "0" * 64, price_groups=(PriceGroup(
            Applicability.unrepresented(),
            (component(DimensionKind.INPUT_TOKENS, "0.10", prov), component(DimensionKind.OUTPUT_TOKENS, "0", prov))),),
            uninterpreted=(uninterpreted_field("$.pricing.request", "0"),))
        self.assertNotEqual(changed.content_digest, self.A)

    def test_retained_value_is_detached(self):
        retained = {"tiers": [1]}
        field = uninterpreted_field("$.pricing.discount", retained)
        before = build_offer_state("mpwo1:" + "0" * 64, uninterpreted=(field,)).content_digest
        retained["tiers"].append(2)
        self.assertEqual(build_offer_state("mpwo1:" + "0" * 64, uninterpreted=(field,)).content_digest, before)

    def test_default_field_class_is_terms_possible(self):                     # AM-9
        self.assertEqual(uninterpreted_field("$.pricing.request", "0").field_class, FieldClass.TERMS_POSSIBLE)


class ContentStructureTests(unittest.TestCase):
    @staticmethod
    def _projected_components(tree):
        """Unpack the D10 component array for a single price group."""
        groups, *_ = tree[1]
        (group,) = groups[1]
        _, components = group[1]
        return components[1]

    def test_each_projection_builds_each_component_tree_once(self):
        prov = provenance()
        first = component(DimensionKind.INPUT_TOKENS, "1", prov)
        second = component(DimensionKind.OUTPUT_TOKENS, "2", prov)
        group = PriceGroup(Applicability.unrepresented(), (second, first))
        args = dict(price_groups=(group,), conditions=(), eligibility=(), usage_limits=(),
                    program_references=(), uninterpreted=())
        for project in (content_tree, identity.canonical_collections):
            with self.subTest(project=project.__name__):
                with patch.object(identity, "_component_tree", wraps=identity._component_tree) as build:
                    project(**args)
                self.assertCountEqual([call.args[0] for call in build.call_args_list], [first, second])

    def test_content_tree_breaks_component_key_ties_but_state_rejects_duplicates(self):
        prov = provenance()
        low = component(DimensionKind.INPUT_TOKENS, "1", prov)
        high = component(DimensionKind.INPUT_TOKENS, "2", prov)
        group = PriceGroup(Applicability.unrepresented(), (high, low))
        args = dict(price_groups=(group,), conditions=(), eligibility=(), usage_limits=(),
                    program_references=(), uninterpreted=())
        forward = dataclasses.replace(group, components=(low, high))
        self.assertEqual(content_tree(**args), content_tree(**dict(args, price_groups=(forward,))))
        low_tree, high_tree = identity._component_tree(low), identity._component_tree(high)
        self.assertLess(encode_tagged(low_tree), encode_tagged(high_tree))
        self.assertEqual(self._projected_components(content_tree(**args)), (low_tree, high_tree))
        with self.assertRaisesRegex(ValueError, "duplicate component"):
            build_offer_state("mpwo1:" + "0" * 64, **args)

    def test_content_tree_orders_other_dimensions_before_breaking_ties_by_text(self):
        base = component(DimensionKind.INPUT_TOKENS, "1", provenance())
        short = dataclasses.replace(base, dimension=Dimension(DimensionKind.OTHER, "a"))
        long = dataclasses.replace(base, dimension=Dimension(DimensionKind.OTHER, "a!"))
        short_tree, long_tree = identity._component_tree(short), identity._component_tree(long)
        # In JSON, the exclamation mark sorts before the closing quote of "a".
        self.assertLess(short.dimension.other, long.dimension.other)
        self.assertGreater(encode_tagged(short_tree), encode_tagged(long_tree))
        group = PriceGroup(Applicability.unrepresented(), (long, short))
        tree = content_tree(price_groups=(group,), conditions=(), eligibility=(), usage_limits=(),
                            program_references=(), uninterpreted=())
        self.assertEqual(self._projected_components(tree), (short_tree, long_tree))

    def test_single_component_still_rejects_nonfinite_amount(self):
        bad = component(DimensionKind.INPUT_TOKENS, "Infinity", provenance())
        group = PriceGroup(Applicability.unrepresented(), (bad,))
        with self.assertRaisesRegex(ValueError, "finite"):
            identity.canonical_collections((group,), (), (), (), (), ())

    def test_build_stores_sorted_collections(self):
        state = zero_state(provenance(), order=("out", "in"))
        kinds = [c.dimension.kind for c in state.price_groups[0].components]
        self.assertEqual(kinds, [DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS])
        conditions = (Condition("b", known("1")), Condition("a", known("2")))
        state = build_offer_state("mpwo1:" + "0" * 64, conditions=conditions,
                                  eligibility=(Eligibility(known("all"), ("z", "a")),))
        self.assertEqual([c.name for c in state.conditions], ["a", "b"])
        self.assertEqual(state.eligibility[0].requirements, ("a", "z"))
        self.assertIsInstance(state, OfferState)

    def test_every_collection_is_order_independent(self):
        prov = provenance()
        limits = (UsageLimit("requests", known(1), known("day"), prov),
                  UsageLimit("tokens", known(5), known("day"), prov))
        refs = (ProgramReference("p2", ProgramReferenceKind.PROMOTION, False, prov),
                ProgramReference("p1", ProgramReferenceKind.CAMPAIGN, True, prov))
        fields = (uninterpreted_field("$.b", 1), uninterpreted_field("$.a", 2))
        forward = build_offer_state("mpwo1:" + "0" * 64, usage_limits=limits,
                                    program_references=refs, uninterpreted=fields)
        backward = build_offer_state("mpwo1:" + "0" * 64, usage_limits=limits[::-1],
                                     program_references=refs[::-1], uninterpreted=fields[::-1])
        self.assertEqual(forward, backward)

    def test_content_digest_function_matches_state(self):
        state = zero_state(provenance())
        self.assertEqual(content_digest(price_groups=state.price_groups, conditions=(), eligibility=(),
                                        usage_limits=(), program_references=(),
                                        uninterpreted=state.uninterpreted), state.content_digest)

    def test_condition_and_limit_contents_change_digest(self):
        base = build_offer_state("mpwo1:" + "0" * 64, conditions=(Condition("a", known("1")),))
        other = build_offer_state("mpwo1:" + "0" * 64, conditions=(Condition("a", known("2")),))
        self.assertNotEqual(base.content_digest, other.content_digest)

    def test_offer_state_rejects_wrong_digest(self):
        state = zero_state(provenance())
        with self.assertRaises(ValueError):
            dataclasses.replace(state, content_digest="0" * 64)

    def test_offer_state_rejects_bad_offer_id(self):
        with self.assertRaises(ValueError):
            build_offer_state("example/model")

    def test_rejects_duplicate_component_dimension_and_role(self):          # review item 1
        prov = provenance()
        group = PriceGroup(Applicability.unrepresented(),
                           (component(DimensionKind.INPUT_TOKENS, "0", prov),
                            component(DimensionKind.INPUT_TOKENS, "1", prov)))
        with self.assertRaises(ValueError):
            build_offer_state("mpwo1:" + "0" * 64, price_groups=(group,))

    def test_same_dimension_with_other_role_is_allowed(self):
        prov = provenance()
        effective = dataclasses.replace(component(DimensionKind.INPUT_TOKENS, "0", prov),
                                        commercial_role=CommercialRole.EFFECTIVE)
        group = PriceGroup(Applicability.unrepresented(),
                           (component(DimensionKind.INPUT_TOKENS, "1", prov), effective))
        self.assertEqual(len(build_offer_state("mpwo1:" + "0" * 64, price_groups=(group,))
                             .price_groups[0].components), 2)

    def test_rejects_duplicate_condition_names(self):
        with self.assertRaises(ValueError):
            build_offer_state("mpwo1:" + "0" * 64,
                              conditions=(Condition("a", known("1")), Condition("a", known("2"))))

    def test_rejects_duplicate_uninterpreted_paths(self):
        with self.assertRaises(ValueError):
            build_offer_state("mpwo1:" + "0" * 64,
                              uninterpreted=(uninterpreted_field("$.a", 1), uninterpreted_field("$.a", 2)))

    def test_rejects_price_groups_with_identical_applicability(self):
        prov = provenance()
        first = PriceGroup(Applicability.unrepresented(), (component(DimensionKind.INPUT_TOKENS, "0", prov),))
        second = PriceGroup(Applicability.unrepresented(), (component(DimensionKind.OUTPUT_TOKENS, "0", prov),))
        with self.assertRaises(ValueError):
            build_offer_state("mpwo1:" + "0" * 64, price_groups=(first, second))

    def test_direct_construction_rejects_non_canonical_order(self):          # review item 3
        conditions = (Condition("b", known("1")), Condition("a", known("2")))
        canonical = build_offer_state("mpwo1:" + "0" * 64, conditions=conditions)
        with self.assertRaises(ValueError):
            dataclasses.replace(canonical, conditions=conditions)
        state = zero_state(provenance())
        group = state.price_groups[0]
        reordered = PriceGroup(group.applicability, group.components[::-1])
        with self.assertRaises(ValueError):
            dataclasses.replace(state, price_groups=(reordered,))
        unsorted = build_offer_state("mpwo1:" + "0" * 64, eligibility=(Eligibility(known("all"), ("a", "z")),))
        with self.assertRaises(ValueError):
            dataclasses.replace(unsorted, eligibility=(Eligibility(known("all"), ("z", "a")),))

    def test_direct_construction_in_canonical_order_is_accepted(self):
        state = zero_state(provenance())
        self.assertEqual(dataclasses.replace(state), state)

    def test_dimension_rules(self):                                           # D6
        Dimension(DimensionKind.OTHER, "video_seconds")
        with self.assertRaises(ValueError):
            Dimension(DimensionKind.OTHER, None)
        with self.assertRaises(ValueError):
            Dimension(DimensionKind.INPUT_TOKENS, "x")

    def test_billing_unit_quantity_is_exact_positive_int(self):
        for bad in (0, -1):
            with self.assertRaises(ValueError):
                BillingUnit("token", bad)
        for bad in (True, Decimal("1"), "1"):
            with self.assertRaises(TypeError):
                BillingUnit("token", bad)

    def test_time_restriction_members(self):                                  # D5
        self.assertEqual(TimeRestriction.none().kind, TimeRestrictionKind.NO_DECLARED_RESTRICTION)
        self.assertEqual(TimeRestriction.recurring("$.window").pointer, "$.window")
        unresolved = TimeRestriction.unresolved("$.window", "unparsed_window")
        self.assertEqual((unresolved.kind, unresolved.reason),
                         (TimeRestrictionKind.RESTRICTION_UNRESOLVED, "unparsed_window"))
        with self.assertRaises(ValueError):
            TimeRestriction(TimeRestrictionKind.NO_DECLARED_RESTRICTION, missing(), None, None, None, None)

    def test_applicability_unrepresented(self):
        appl = Applicability.unrepresented()
        self.assertEqual(appl.time_restriction, TimeRestriction.none())
        self.assertEqual(appl.region.state.name, "NOT_REPRESENTED")

    def test_provenance_never_enters_content(self):
        state = zero_state(provenance())
        text = encode_tagged(content_tree(price_groups=state.price_groups, conditions=(), eligibility=(),
                                          usage_limits=(), program_references=(),
                                          uninterpreted=state.uninterpreted))
        for excluded in ("openrouter", "provenance", "snapshot", "r1", state.offer_id, "2026-11-17"):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, text)
        with self.assertRaises(TypeError):
            build_offer_state("mpwo1:" + "0" * 64, price_groups=[])


if __name__ == "__main__":
    unittest.main()

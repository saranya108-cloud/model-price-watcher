"""Gate 1b U3a: policy registry, source recognition and manifest digest (D.3, D.6, AM-7, AM-8, AM-14)."""

import dataclasses
import unittest
from decimal import Decimal, localcontext

from model_price_watcher import acquisition, contracts
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.offers.canonical import encode_tagged
from model_price_watcher.offers.model import (
    DiscriminatorKind, ProductDiscriminator, SnapshotInconsistencyReason, UnsupportedSourceReason,
)
from model_price_watcher.offers.registry import (
    OPENROUTER_ACQUISITION_CONTRACT, POLICY_MANIFEST, ClassificationRule, DiscriminatorEmission,
    DiscriminatorEmissionError, Manifest, PolicyDeclaration, PolicyPosture, RecognitionOutcome, RegistryError,
    SourceBinding, SourceRecognition, VariableField, VariableRule, declaration_for, emit_discriminator,
    manifest_digest, manifest_tree, recognize_source, require_declared_discriminator, validate_manifest,
)
from model_price_watcher.offers.values import PolicyRef

K = DiscriminatorKind
URL = "https://fictional.example/models"
REF = PolicyRef("mpw-offers-fictional", 1)
TIER = DiscriminatorEmission(K.SERVICE_TIER_PRODUCT, "$.tier", "fictional-docs#tiers",
                             (("flex", "flex"), ("priority", "priority")))
F_POLICY = PolicyDeclaration(REF, PolicyPosture.INTERPRETING, (K.SERVICE_TIER_PRODUCT,), (TIER,))
COUNT = VariableField("total_count", VariableRule.ROW_COUNT)
F_BINDING = SourceBinding("fictional.api.v1", "fictional", URL, (("contract", "fictional-v1"),), (COUNT,), REF)
RULE = ClassificationRule("fictional-rule", 1)
FICTIONAL = Manifest((F_BINDING,), (F_POLICY,), (RULE,))
PLAIN = PolicyDeclaration(REF, PolicyPosture.INTERPRETING, (), ())


def binding(**changes):
    return dataclasses.replace(F_BINDING, **changes)


class DeclarationTests(unittest.TestCase):
    def test_valid_manifest(self):
        self.assertIsNone(validate_manifest(FICTIONAL))
        self.assertIsNone(validate_manifest(Manifest((), (), ())))
        self.assertIs(declaration_for(FICTIONAL, REF), F_POLICY)
        with self.assertRaises(RegistryError): declaration_for(FICTIONAL, PolicyRef("mpw-offers-fictional", 2))
        hash(FICTIONAL)

    def test_registry_error_is_its_own_runtime_error(self):
        self.assertTrue(issubclass(RegistryError, RuntimeError))
        self.assertFalse(issubclass(RegistryError, (ValueError, TypeError)))
        self.assertIsNot(RegistryError, contracts.RegistryError)

    def test_oi13_discriminator_output_needs_a_contract(self):
        I = PolicyPosture.INTERPRETING
        for kinds, emissions in [((K.SERVICE_TIER_PRODUCT,), ()), ((), (TIER,)),
                                 ((K.SERVICE_TIER_PRODUCT, K.ROUTE_PRODUCT), (TIER,)),
                                 ((K.SERVICE_TIER_PRODUCT,), (TIER, TIER)),
                                 ((K.SERVICE_TIER_PRODUCT, K.SERVICE_TIER_PRODUCT), (TIER,))]:
            with self.assertRaises(RegistryError): PolicyDeclaration(REF, I, kinds, emissions)

    def test_emission_contract_rules(self):
        good = (K.SERVICE_TIER_PRODUCT, "$.tier", "fictional-docs#tiers", (("flex", "flex"),))
        for index, bad in [(0, "SERVICE_TIER_PRODUCT"), (1, " "), (2, ""), (3, ()), (3, [("flex", "flex")]),
                           (3, (("flex", "flex"), ("flex", "priority"))), (3, (("flex", " "),)),
                           (3, (("flex", "a\x00b"),)), (3, ((5, "flex"),)), (3, (("flex", 5),)),
                           (3, (["flex", "flex"],)), (3, (("flex",),))]:
            args = list(good); args[index] = bad
            with self.subTest(index=index, bad=bad), self.assertRaises(RegistryError):
                DiscriminatorEmission(*args)
        DiscriminatorEmission(K.SERVICE_TIER_PRODUCT, "$.tier", "ref", (("Flex", "flex"), ("flex", "flex")))  # G9

    def test_binding_rules(self):
        for changes in [dict(binding_id=" "), dict(provider=5), dict(location=""), dict(fixed_metadata=()),
                        dict(fixed_metadata=[("contract", "fictional-v1")]),
                        dict(fixed_metadata=(("contract", "a"), ("contract", "b"))),
                        dict(fixed_metadata=(("contract", 1),)), dict(fixed_metadata=(("total_count", "x"),)),
                        dict(variable_fields=(COUNT, COUNT)), dict(variable_fields=("total_count",)),
                        dict(policy=("mpw-offers-fictional", 1))]:
            with self.subTest(changes=changes), self.assertRaises(RegistryError): binding(**changes)

    def test_rule_and_variable_field_rules(self):
        for args in [("", 1), ("r", 0), ("r", True), ("r", "1")]:
            with self.assertRaises(RegistryError): ClassificationRule(*args)
        for args in [("", VariableRule.ROW_COUNT), ("total_count", "ROW_COUNT")]:
            with self.assertRaises(RegistryError): VariableField(*args)

    def test_manifest_rules(self):
        other = PolicyDeclaration(PolicyRef("mpw-offers-other", 1), PolicyPosture.EVIDENCE_ONLY, (), ())
        v2 = PolicyDeclaration(PolicyRef("mpw-offers-fictional", 2), PolicyPosture.INTERPRETING, (), ())
        for bindings, policies, rules in [
                ((F_BINDING, F_BINDING), (F_POLICY,), ()),                       # duplicate binding_id
                ((F_BINDING,), (), ()),                                          # no declaration
                ((F_BINDING,), (v2,), ()),                                       # version differs
                ((F_BINDING,), (F_POLICY, other), ()),                           # declaration never bound
                ((F_BINDING, binding(binding_id="b2", provider="p2", policy=v2.ref)), (F_POLICY, v2), ()),  # one policy_id twice
                ((F_BINDING,), (F_POLICY,), (RULE, RULE)),                       # duplicate rule_id
                ([F_BINDING], (F_POLICY,), ()), ((F_BINDING,), (F_POLICY,), None), (("x",), (), ())]:
            with self.assertRaises(RegistryError): Manifest(bindings, policies, rules)

    def test_no_overlapping_bindings(self):                                    # G4
        def two(second):
            return Manifest((F_BINDING, second), (PLAIN,), ())
        with self.assertRaises(RegistryError): two(binding(binding_id="b2"))
        with self.assertRaises(RegistryError):                                  # same key set, other partition
            two(binding(binding_id="b2", fixed_metadata=(("contract", "fictional-v1"), ("total_count", "2")),
                        variable_fields=()))
        two(binding(binding_id="b2", fixed_metadata=(("contract", "fictional-v2"),)))      # differs in a fixed value
        two(binding(binding_id="b2", location=URL + "?v=2"))
        two(binding(binding_id="b2", fixed_metadata=(("contract", "fictional-v1"), ("scope", "x"))))

    def test_validation_is_repeated_on_call(self):                             # §D.3 "and when called"
        broken = Manifest((F_BINDING,), (F_POLICY,), ())
        object.__setattr__(broken, "bindings", (F_BINDING, F_BINDING))
        with self.assertRaises(RegistryError): validate_manifest(broken)
        with self.assertRaises(RegistryError): validate_manifest("manifest")


O, U, S = RecognitionOutcome, UnsupportedSourceReason, SnapshotInconsistencyReason
META = {"contract": "fictional-v1", "total_count": 2}


def rec(manifest=FICTIONAL, provider="fictional", location=URL, metadata=META, rows=2):
    return recognize_source(manifest, provider=provider, location=location, metadata=metadata, row_count=rows)


def facts(result):
    return (result.outcome, result.binding, result.unsupported_reason, result.inconsistency_reason)


class Sneaky(str):
    def __eq__(self, other): return True
    __hash__ = str.__hash__


class RecognitionTests(unittest.TestCase):
    def test_recognized(self):
        self.assertEqual(facts(rec()), (O.RECOGNIZED, F_BINDING, None, None))

    def test_recognition_order(self):                                          # AM-14 §1
        wrong = {"contract": "other", "extra": 1}
        for kwargs, reason in [
                (dict(provider="nobody", location="x", metadata=wrong), U.UNKNOWN_PROVIDER),
                (dict(provider="Fictional"), U.UNKNOWN_PROVIDER),
                (dict(location="x", metadata=wrong), U.LOCATION_MISMATCH),
                (dict(location=URL + "/"), U.LOCATION_MISMATCH),                 # IS-7 different URL
                (dict(metadata=dict(META, contract="other", extra=1)), U.KEY_SET_MISMATCH),   # IS-7 extra key
                (dict(metadata={"contract": "fictional-v1"}), U.KEY_SET_MISMATCH),
                (dict(metadata={}), U.KEY_SET_MISMATCH),
                (dict(metadata={"contract": "fictional-v1", Sneaky("total_count"): 2}), U.KEY_SET_MISMATCH),
                (dict(metadata={"contract": "other", "total_count": True}), U.CONTRACT_VALUE_MISMATCH)]:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(facts(rec(**kwargs)), (O.UNSUPPORTED_SOURCE, None, reason, None))

    def test_fixed_values_must_be_exact_str(self):
        for value in (Sneaky("fictional-v1"), Sneaky("x"), None, 1, Decimal("1"), True, {}, [], {"a": [1]}):
            with self.subTest(value=repr(value)):
                result = rec(metadata={"contract": value, "total_count": 2})
                self.assertIs(result.unsupported_reason, U.CONTRACT_VALUE_MISMATCH)

    def test_unsupported_source_never_reads_the_count(self):                   # IS-9, registry share
        self.assertIs(rec(provider="nobody", metadata={"total_count": 0}, rows=0).outcome, O.UNSUPPORTED_SOURCE)

    def test_is3_total_count_invalid(self):
        for value in (True, False, "2", Decimal("1.5"), 1.5, 2.0, -1, Decimal("-1"), None, [2],
                      Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity")):
            for rows in (1, 2):
                with self.subTest(value=repr(value), rows=rows):
                    self.assertEqual(facts(rec(metadata=dict(META, total_count=value), rows=rows)),
                                     (O.SNAPSHOT_INCONSISTENT, F_BINDING, None, S.TOTAL_COUNT_INVALID))

    def test_is3_total_count_mismatch(self):
        for value in (3, Decimal("3"), 0, Decimal("0"), Decimal("1E+999999")):
            with self.subTest(value=repr(value)):
                self.assertEqual(facts(rec(metadata=dict(META, total_count=value))),
                                 (O.SNAPSHOT_INCONSISTENT, F_BINDING, None, S.TOTAL_COUNT_MISMATCH))

    def test_count_forms_that_match(self):
        for value in (2, Decimal("2"), Decimal("2.0"), Decimal("0.2E+1"), Decimal("2.000")):
            self.assertIs(rec(metadata=dict(META, total_count=value)).outcome, O.RECOGNIZED)

    def test_empty_snapshots(self):
        self.assertIs(rec(metadata=dict(META, total_count=0), rows=0).outcome, O.RECOGNIZED)             # IS-10
        self.assertIs(rec(metadata=dict(META, total_count=Decimal("0")), rows=0).outcome, O.RECOGNIZED)
        self.assertIs(rec(metadata=dict(META, total_count=3), rows=0).inconsistency_reason,               # IS-11
                      S.TOTAL_COUNT_MISMATCH)

    def test_ambient_decimal_context_is_irrelevant(self):
        with localcontext() as context:
            context.prec = 1
            self.assertIs(rec(metadata=dict(META, total_count=Decimal("12345")), rows=12345).outcome, O.RECOGNIZED)
            self.assertIs(rec(metadata=dict(META, total_count=Decimal("12345.5")), rows=12345).inconsistency_reason,
                          S.TOTAL_COUNT_INVALID)
            self.assertIs(rec(metadata=dict(META, total_count=Decimal("12346")), rows=12345).inconsistency_reason,
                          S.TOTAL_COUNT_MISMATCH)

    def test_two_bindings_split_by_fixed_value(self):                          # the CI v1 / v2 shape
        second = binding(binding_id="fictional.api.v2", fixed_metadata=(("contract", "fictional-v2"),))
        both = Manifest((F_BINDING, second), (PLAIN,), ())
        self.assertIs(rec(both).binding, F_BINDING)
        self.assertIs(rec(both, metadata=dict(META, contract="fictional-v2")).binding, second)
        self.assertIs(rec(both, metadata=dict(META, contract="fictional-v3")).unsupported_reason,
                      U.CONTRACT_VALUE_MISMATCH)

    def test_caller_errors_and_untouched_input(self):
        for kwargs, error in [(dict(provider=Sneaky("fictional")), TypeError), (dict(location=None), TypeError),
                              (dict(metadata=(("contract", "fictional-v1"),)), TypeError),
                              (dict(rows=True), TypeError), (dict(rows=Decimal("2")), TypeError),
                              (dict(rows=-1), ValueError), (dict(manifest=(F_BINDING,)), TypeError)]:
            with self.subTest(kwargs=kwargs), self.assertRaises(error): rec(**kwargs)
        metadata = {"contract": "fictional-v1", "total_count": Decimal("2")}
        rec(metadata=metadata)
        self.assertEqual(metadata, {"contract": "fictional-v1", "total_count": Decimal("2")})

    def test_manifest_is_revalidated_on_call(self):
        broken = Manifest((F_BINDING,), (F_POLICY,), ())
        object.__setattr__(broken, "policies", ())
        with self.assertRaises(RegistryError): rec(broken)

    def test_recognition_record_is_consistent(self):
        for args in [(O.RECOGNIZED, None, None, None), (O.RECOGNIZED, F_BINDING, U.UNKNOWN_PROVIDER, None),
                     (O.UNSUPPORTED_SOURCE, F_BINDING, U.UNKNOWN_PROVIDER, None),
                     (O.UNSUPPORTED_SOURCE, None, None, None),
                     (O.SNAPSHOT_INCONSISTENT, None, None, S.TOTAL_COUNT_INVALID),
                     (O.SNAPSHOT_INCONSISTENT, F_BINDING, None, None)]:
            with self.assertRaises(ValueError): SourceRecognition(*args)

    def test_reason_order(self):
        self.assertEqual([r.name for r in U],
                         ["UNKNOWN_PROVIDER", "LOCATION_MISMATCH", "KEY_SET_MISMATCH", "CONTRACT_VALUE_MISMATCH"])
        self.assertEqual([r.name for r in S], ["TOTAL_COUNT_INVALID", "TOTAL_COUNT_MISMATCH"])


class EmissionTests(unittest.TestCase):
    RENAMED = PolicyDeclaration(REF, PolicyPosture.INTERPRETING, (K.SERVICE_TIER_PRODUCT,), (
        DiscriminatorEmission(K.SERVICE_TIER_PRODUCT, "$.tier", "fictional-docs#tiers", (("FLEX_TIER", "flex"),)),))

    def test_emits_only_through_the_mapping(self):
        self.assertEqual(emit_discriminator(F_POLICY, K.SERVICE_TIER_PRODUCT, "flex"),
                         ProductDiscriminator(K.SERVICE_TIER_PRODUCT, "flex"))
        self.assertEqual(emit_discriminator(self.RENAMED, K.SERVICE_TIER_PRODUCT, "FLEX_TIER").value, "flex")

    def test_oi13_outside_the_mapping_propagates(self):
        for source in ("batch", "Flex", " flex", "", 5, None, True, Sneaky("flex")):
            with self.subTest(source=repr(source)), self.assertRaises(DiscriminatorEmissionError):
                emit_discriminator(F_POLICY, K.SERVICE_TIER_PRODUCT, source)
        with self.assertRaises(DiscriminatorEmissionError): emit_discriminator(F_POLICY, K.ROUTE_PRODUCT, "flex")
        with self.assertRaises(DiscriminatorEmissionError): emit_discriminator(PLAIN, K.SERVICE_TIER_PRODUCT, "flex")
        with self.assertRaises(DiscriminatorEmissionError):
            emit_discriminator(self.RENAMED, K.SERVICE_TIER_PRODUCT, "flex")

    def test_emitted_keys_are_checked_against_the_declaration(self):
        tier = lambda value: ProductDiscriminator(K.SERVICE_TIER_PRODUCT, value)
        self.assertIsNone(require_declared_discriminator(F_POLICY, None))
        self.assertIsNone(require_declared_discriminator(PLAIN, None))
        self.assertIsNone(require_declared_discriminator(F_POLICY, tier("priority")))
        self.assertIsNone(require_declared_discriminator(self.RENAMED, tier("flex")))
        for policy, discriminator in [(F_POLICY, tier("batch")), (PLAIN, tier("flex")),
                                      (self.RENAMED, tier("FLEX_TIER")),
                                      (F_POLICY, ProductDiscriminator(K.ROUTE_PRODUCT, "flex"))]:
            with self.assertRaises(DiscriminatorEmissionError): require_declared_discriminator(policy, discriminator)

    def test_error_types(self):
        self.assertTrue(issubclass(DiscriminatorEmissionError, RuntimeError))
        self.assertFalse(issubclass(DiscriminatorEmissionError, (RegistryError, ValueError, TypeError)))
        with self.assertRaises(TypeError): emit_discriminator(REF, K.SERVICE_TIER_PRODUCT, "flex")
        with self.assertRaises(TypeError): emit_discriminator(F_POLICY, "SERVICE_TIER_PRODUCT", "flex")
        with self.assertRaises(TypeError): require_declared_discriminator(F_POLICY, ("SERVICE_TIER_PRODUCT", "flex"))


FICTIONAL_DIGEST = "674f351ce7ef22d73e3c5d7d710481c0effe0088988e46b23f19f3463a4b49d3"
PRODUCTION_DIGEST = "cd31b54e3ca58e01d7214038880ed966bff6e10336cfc1cbfe4e987314ab18cd"


class ManifestDigestTests(unittest.TestCase):
    def test_golden_text_and_digest(self):
        self.assertEqual(encode_tagged(manifest_tree(FICTIONAL)),
            '["a",[["a",[["a",[["s","fictional.api.v1"],["s","fictional"],["s","https://fictional.example/models"],'
            '["a",[["a",[["s","contract"],["s","fictional-v1"]]]]],["a",[["a",[["s","total_count"],["e","ROW_COUNT"]]]]],'
            '["a",[["s","mpw-offers-fictional"],["d","1e0"]]]]]]],'
            '["a",[["a",[["s","mpw-offers-fictional"],["d","1e0"],["e","INTERPRETING"],["a",[["e","SERVICE_TIER_PRODUCT"]]],'
            '["a",[["a",[["e","SERVICE_TIER_PRODUCT"],["s","$.tier"],["s","fictional-docs#tiers"],'
            '["a",[["a",[["s","flex"],["s","flex"]]],["a",[["s","priority"],["s","priority"]]]]]]]]]]]]],'
            '["a",[["a",[["s","fictional-rule"],["d","1e0"]]]]]]]')
        self.assertEqual(manifest_digest(FICTIONAL), FICTIONAL_DIGEST)

    def test_declaration_order_does_not_matter(self):
        tier = dataclasses.replace(TIER, value_mapping=tuple(reversed(TIER.value_mapping)))
        policy = dataclasses.replace(F_POLICY, emissions=(tier,))
        self.assertEqual(manifest_digest(Manifest((F_BINDING,), (policy,), (RULE,))), FICTIONAL_DIGEST)
        second = binding(binding_id="a.first", provider="other")
        self.assertEqual(manifest_digest(Manifest((F_BINDING, second), (F_POLICY,), ())),
                         manifest_digest(Manifest((second, F_BINDING), (F_POLICY,), ())))

    def test_pf7_any_manifest_change_changes_the_digest(self):
        ref2 = PolicyRef("mpw-offers-fictional", 2)
        wider = dataclasses.replace(TIER, value_mapping=TIER.value_mapping + (("batch", "batch"),))
        variants = [
            Manifest((F_BINDING,), (F_POLICY,), (ClassificationRule("fictional-rule", 2),)),   # rule state
            Manifest((F_BINDING,), (F_POLICY,), ()),
            Manifest((binding(location=URL + "?v=2"),), (F_POLICY,), (RULE,)),
            Manifest((binding(fixed_metadata=(("contract", "fictional-v2"),)),), (F_POLICY,), (RULE,)),
            Manifest((binding(variable_fields=()),), (F_POLICY,), (RULE,)),
            Manifest((binding(policy=ref2),), (dataclasses.replace(F_POLICY, ref=ref2),), (RULE,)),
            Manifest((F_BINDING,), (dataclasses.replace(F_POLICY, posture=PolicyPosture.EVIDENCE_ONLY),), (RULE,)),
            Manifest((F_BINDING,), (dataclasses.replace(F_POLICY, emissions=(wider,)),), (RULE,)),
            Manifest((F_BINDING,), (PLAIN,), (RULE,)),
        ]
        digests = [manifest_digest(m) for m in variants]
        self.assertEqual(digests[0], "76d0c318daee5a8a8defdc45572ede46615f8fc3eccaabbc7c8260a8e8e765d2")
        self.assertEqual(len(set(digests + [FICTIONAL_DIGEST])), len(variants) + 1)

    def test_digest_revalidates(self):
        broken = Manifest((F_BINDING,), (F_POLICY,), ())
        object.__setattr__(broken, "policies", ())
        with self.assertRaises(RegistryError): manifest_digest(broken)


class ProductionManifestTests(unittest.TestCase):
    def setUp(self):
        self.by_id = {b.binding_id: b for b in POLICY_MANIFEST.bindings}

    def test_bindings(self):
        self.assertEqual(set(self.by_id), {"openrouter.api.v1", "ci.public.v1", "ci.public.v2"})
        o, v1, v2 = (self.by_id[k] for k in ("openrouter.api.v1", "ci.public.v1", "ci.public.v2"))
        self.assertEqual((o.provider, o.location), ("openrouter", acquisition.OPENROUTER_CATALOG_URL))
        self.assertEqual(dict(o.fixed_metadata), {"acquisition_contract": "openrouter-models-v1"})
        self.assertEqual(o.variable_fields, (VariableField("total_count", VariableRule.ROW_COUNT),))
        for b, fixed in ((v1, legacy.V1_SOURCE_METADATA), (v2, legacy.SOURCE_METADATA)):
            self.assertEqual((b.provider, b.location), (legacy.STREAM_ID, legacy.SOURCE_URL))
            self.assertEqual(dict(b.fixed_metadata), fixed)
            self.assertEqual(b.variable_fields, ())
        self.assertEqual([(b.policy.policy_id, b.policy.version) for b in (o, v1, v2)],
                         [("mpw-offers-openrouter", 1), ("mpw-offers-ci-v1", 1), ("mpw-offers-ci-v2", 1)])

    def test_contract_literal_is_pinned(self):                                 # §H
        self.assertEqual(OPENROUTER_ACQUISITION_CONTRACT, acquisition._CONTRACT)

    def test_policies_and_oi14_zero_emission_contracts(self):
        postures = {p.ref.policy_id: p.posture for p in POLICY_MANIFEST.policies}
        self.assertEqual(postures, {"mpw-offers-openrouter": PolicyPosture.INTERPRETING,
                                    "mpw-offers-ci-v1": PolicyPosture.INTERPRETING,
                                    "mpw-offers-ci-v2": PolicyPosture.EVIDENCE_ONLY})
        for policy in POLICY_MANIFEST.policies:
            self.assertEqual((policy.discriminator_kinds, policy.emissions), ((), ()))
        self.assertEqual([(rule.rule_id, rule.version) for rule in POLICY_MANIFEST.classification_rules], [
            ("cls.normal_list", 1), ("cls.discount.list_effective", 1), ("cls.promotion.established", 1),
            ("cls.time_limited", 1), ("cls.batch", 1), ("cls.service_tier", 1), ("cls.time_window", 1),
            ("cls.free.discovery", 1)])                                             # U6e; AM-1 §5

    def test_manifest_is_immutable_and_valid(self):
        self.assertIsNone(validate_manifest(POLICY_MANIFEST))
        hash(POLICY_MANIFEST)                                                   # tuples and str all the way down
        self.assertIs(type(self.by_id["ci.public.v1"].fixed_metadata), tuple)

    def test_production_digest(self):
        self.assertEqual(manifest_digest(POLICY_MANIFEST), PRODUCTION_DIGEST)

    def test_recognizes_real_source_shapes(self):
        def outcome(provider, location, metadata, rows=0):
            r = recognize_source(POLICY_MANIFEST, provider=provider, location=location, metadata=metadata, row_count=rows)
            return (r.binding.binding_id if r.binding else None, r.unsupported_reason, r.inconsistency_reason)
        OR, CI = acquisition.OPENROUTER_CATALOG_URL, legacy.SOURCE_URL
        contract = {"acquisition_contract": "openrouter-models-v1"}
        self.assertEqual(outcome("openrouter", OR, dict(contract, total_count=Decimal("2")), 2),
                         ("openrouter.api.v1", None, None))
        self.assertEqual(outcome("openrouter", OR, contract), (None, U.KEY_SET_MISMATCH, None))
        self.assertEqual(outcome("openrouter", CI, dict(contract, total_count=0)), (None, U.LOCATION_MISMATCH, None))
        self.assertEqual(outcome("openrouter", OR, dict(contract, total_count=Decimal("3")), 2),
                         ("openrouter.api.v1", None, S.TOTAL_COUNT_MISMATCH))
        self.assertEqual(outcome(legacy.STREAM_ID, CI, dict(legacy.V1_SOURCE_METADATA), 5), ("ci.public.v1", None, None))
        self.assertEqual(outcome(legacy.STREAM_ID, CI, dict(legacy.SOURCE_METADATA), 97), ("ci.public.v2", None, None))
        self.assertEqual(outcome(legacy.STREAM_ID, CI, dict(legacy.SOURCE_METADATA, interpretation_policy="v3")),
                         (None, U.CONTRACT_VALUE_MISMATCH, None))
        self.assertEqual(outcome(legacy.STREAM_ID, CI, dict(legacy.SOURCE_METADATA, total_count=97), 97),
                         (None, U.KEY_SET_MISMATCH, None))
        self.assertEqual(outcome("deepinfra", OR, contract), (None, U.UNKNOWN_PROVIDER, None))


if __name__ == "__main__":
    unittest.main()

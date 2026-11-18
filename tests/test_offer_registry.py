"""Gate 1b U3a: policy registry, source recognition and manifest digest (D.3, D.6, AM-7, AM-8, AM-14)."""

import dataclasses
import unittest
from decimal import Decimal, localcontext

from model_price_watcher import acquisition, contracts
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.offers.canonical import encode_tagged
from model_price_watcher.offers.model import DiscriminatorKind, ProductDiscriminator
from model_price_watcher.offers.registry import (
    ClassificationRule, DiscriminatorEmission, Manifest, PolicyDeclaration, PolicyPosture, RegistryError,
    SourceBinding, VariableField, VariableRule, declaration_for, validate_manifest,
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


if __name__ == "__main__":
    unittest.main()

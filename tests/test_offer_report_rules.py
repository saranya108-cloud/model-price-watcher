"""Gate 1b U6e, task 1: the rules and the change projection the report will use (Revision 2 §D.3, §E.8;
AM-3 §1–§2, AM-6 §1, AM-10 §1, AM-12 §1)."""

import ast
import dataclasses
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from model_price_watcher import acquisition
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import SourceMetadata
from model_price_watcher.offers.changes import observed_changes, project_observed
from model_price_watcher.offers.compare import ComparisonRules, uniform_rules
from model_price_watcher.offers.free import FreeRules
from model_price_watcher.offers.interpret import PolicyRules, production_policies, production_rules
from model_price_watcher.offers.model import BillingScope, Dimension, DimensionKind
from model_price_watcher.offers.policies import ci_v1, ci_v2, openrouter
from model_price_watcher.offers.reduce import reduce_history
from model_price_watcher.offers.registry import POLICY_MANIFEST, PolicyPosture
from model_price_watcher.providers import openrouter as openrouter_parser
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
OFFERS = Path(__file__).resolve().parents[1] / "src" / "model_price_watcher" / "offers"
FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_catalog.json"


def frame(n, records, at):
    source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                            {"acquisition_contract": "openrouter-models-v1", "total_count": len(records)})
    parsed = openrouter_parser.parse_catalog(json.dumps({"data": records}), observed_at=at, source=source)
    rows = tuple(ObservationRecord(n, item.offering_id, at, item.input_usd_per_million, item.output_usd_per_million,
                                   item.unsupported_pricing, item.raw_offering, None) for item in parsed.observations)
    return SnapshotFrame(SnapshotRecord(n, "openrouter", at, at, source), rows)


class PolicyRulesTests(unittest.TestCase):
    def test_openrouter_declares_its_scope_label(self):
        self.assertEqual(openrouter.BILLING_SCOPE_LABEL, "openrouter_catalog_pricing_record")
        self.assertFalse(hasattr(ci_v1, "BILLING_SCOPE_LABEL"))                      # its label is its scope code
        self.assertEqual(ci_v1.PARTIAL_RATE_SCOPE_CODE, "ci_v1_advertised_base_token_rates")

    def test_policy_rules_record(self):
        comparison = uniform_rules((DimensionKind.INPUT_TOKENS,), ("execution_mode",), ())
        free = FreeRules((IN,), BillingScope("a_scope", None, False), (), (), ())
        made = PolicyRules(comparison, free)
        self.assertEqual([field.name for field in dataclasses.fields(PolicyRules)], ["comparison", "free"])
        self.assertEqual((made.comparison, made.free), (comparison, free))
        self.assertIs(type(made.comparison), ComparisonRules)
        self.assertEqual(made, PolicyRules(comparison, free))
        hash(made)
        for bad in (dict(comparison=None), dict(comparison=free), dict(comparison="rules"), dict(free=None),
                    dict(free=comparison), dict(free=("a_scope",))):
            with self.subTest(bad=sorted(bad)), self.assertRaises(TypeError):
                dataclasses.replace(made, **bad)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            made.free = None

    def test_production_rules_are_built_from_each_policys_declarations(self):
        made = production_rules()
        self.assertIs(type(made), dict)
        interpreting = {item.ref for item in POLICY_MANIFEST.policies if item.posture is PolicyPosture.INTERPRETING}
        self.assertEqual(set(made), interpreting)
        self.assertEqual(set(made), {ci_v1.POLICY, openrouter.POLICY})
        self.assertLessEqual(set(made), set(production_policies()))
        self.assertNotIn(ci_v2.POLICY, made)                                         # AM-6 §4: evidence only
        for policy, scope in ((openrouter, BillingScope("openrouter_catalog_pricing_record", "$.pricing", True)),
                              (ci_v1, BillingScope("ci_v1_advertised_base_token_rates", None, False))):
            with self.subTest(policy=policy.POLICY.policy_id):
                self.assertEqual(made[policy.POLICY], PolicyRules(
                    uniform_rules(policy.PRIMARY_SCOPE, policy.APPLICABILITY_REQUIREMENTS,
                                  policy.SUPPORTED_SCENARIOS),
                    FreeRules((IN, OUT), scope, (), (), ())))
                held = made[policy.POLICY]
                self.assertEqual(held.comparison.required_dimensions, (IN, OUT))
                self.assertEqual(held.comparison.component_requirements, ("execution_mode", "service_tier"))
                self.assertEqual({scenarios for _, scenarios in held.comparison.supported_scenarios}, {()})
                self.assertEqual((held.free.required_dimensions, held.free.overage, held.free.rate_modifier_paths),
                                 ((), (), ()))                                       # AM-3 §3: no such rule declared

    def test_production_rules_are_a_fresh_dict_each_time(self):
        first, second = production_rules(), production_rules()
        self.assertIsNot(first, second)
        first.clear()
        self.assertEqual((len(second), len(production_rules())), (2, 2))


class ProjectObservedTests(unittest.TestCase):
    def setUp(self):
        records = json.loads(FIXTURE.read_text(encoding="utf-8"))["data"]

        def priced(prompt, other):
            pricing = {"example/model": prompt, "Example/Model": other}
            return [dict(item, pricing=dict(item["pricing"], prompt=pricing[item["id"]])) if item["id"] in pricing
                    else item for item in records]
        self.frames = (frame(1, records, T0), frame(2, priced("0.000001", "0.0000005"), T0 + HOUR),
                       frame(3, priced("0.000001", "0.0000007"), T0 + 2 * HOUR))
        self.reduction = reduce_history(POLICY_MANIFEST, production_policies(), "openrouter", self.frames)

    def test_it_is_the_observed_changes_of_every_offer_in_offer_order(self):
        expected = tuple(change for offer in self.reduction.offers for change in observed_changes(offer))
        self.assertEqual(sorted(item.aggregate.name for item in expected), ["DECREASE", "DECREASE", "INCREASE"])
        ids = [item.offer_id for item in expected]
        self.assertEqual((ids, len(set(ids))), (sorted(ids), 2))
        made = project_observed(self.frames, self.reduction)
        self.assertEqual(made, expected)
        self.assertIs(type(made), tuple)
        self.assertEqual({item.legacy for item in made}, {None})

    def test_the_frames_are_not_read(self):
        expected = project_observed(self.frames, self.reduction)
        for frames in (None, (), self.frames[:1], "frames"):
            self.assertEqual(project_observed(frames, self.reduction), expected)
        self.assertEqual(project_observed((), reduce_history(POLICY_MANIFEST, production_policies(), "openrouter", ())),
                         ())


class TidyTests(unittest.TestCase):
    def test_compare_imports_in_one_block(self):
        body = ast.parse((OFFERS / "compare.py").read_text(encoding="utf-8")).body
        kinds = [isinstance(node, (ast.Import, ast.ImportFrom)) for node in body[1:]]
        self.assertTrue(kinds[0])
        self.assertEqual(kinds, sorted(kinds, reverse=True))                         # no import after other code
        self.assertNotIn("noqa", (OFFERS / "compare.py").read_text(encoding="utf-8"))

    def test_interpret_imports_compare_only_inside_functions(self):                  # T15: compare imports interpret
        body = ast.parse((OFFERS / "interpret.py").read_text(encoding="utf-8")).body
        top = [node.module for node in body if isinstance(node, ast.ImportFrom)]
        self.assertNotIn("compare", top)
        self.assertNotIn("reduce", top)
        self.assertIn("free", top)


if __name__ == "__main__":
    unittest.main()

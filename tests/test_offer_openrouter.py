"""Gate 1b U4: the OpenRouter v1 policy (G.1; AM-3 §1–§2, AM-9, AM-10 §1, AM-11; PR-1, IS-1, IS-2, IS-4,
IS-8, IS-12, IS-13)."""

import dataclasses
import json
import os
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, storage
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import AdvertisedQuoteBasis, AdvertisedTokenQuote, SourceMetadata
from model_price_watcher.offers.canonical import digest, encode_tagged
from model_price_watcher.offers.identity import content_tree, offer_id
from model_price_watcher.offers.interpret import interpret_frames, production_policies, read_offers
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, BillingUnit, CloseReason, CommercialRole, DimensionKind, NotCurrentReason,
    ObservationOutcome, OfferKey, Presence, SnapshotInconsistencyReason, SnapshotOutcome,
)
from model_price_watcher.offers.policies import openrouter as policy
from model_price_watcher.offers.reduce import reduce_history
from model_price_watcher.offers.registry import (
    OPENROUTER_ACQUISITION_CONTRACT, POLICY_MANIFEST, PolicyPosture, declaration_for,
)
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, malformed,
    missing, null,
)
from model_price_watcher.providers import openrouter as parser
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
DAY, HOUR = timedelta(days=1), timedelta(hours=1)
OO, SO = ObservationOutcome, SnapshotOutcome
FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_catalog.json"


def source(count):
    return SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                          {"acquisition_contract": "openrouter-models-v1", "total_count": count})


def frame(n, records, *, count=None, at=None, observed_at=None):
    """Snapshot ``n``, completed ``n`` days after T0, holding ``records`` as the accepted parser reads them."""
    at = T0 + n * DAY if at is None else at
    observed_at = at if observed_at is None else observed_at
    made = source(len(records) if count is None else count)
    parsed = parser.parse_catalog(json.dumps({"data": list(records)}), observed_at=observed_at, source=made)
    assert parsed.accepted, parsed.diagnostics
    rows = tuple(ObservationRecord(n, o.offering_id, observed_at, o.input_usd_per_million, o.output_usd_per_million,
                                   o.unsupported_pricing, o.raw_offering, None) for o in parsed.observations)
    return SnapshotFrame(SnapshotRecord(n, "openrouter", at - timedelta(seconds=5), at, made), rows)


def fixture_frame(n=1):
    return frame(n, json.loads(FIXTURE.read_text(encoding="utf-8"))["data"])


def changed(made, offering_id, **changes):
    """``made`` with one row's fields replaced."""
    rows = tuple(dataclasses.replace(row, **changes) if row.offering_id == offering_id else row
                 for row in made.observations)
    assert rows != made.observations
    return SnapshotFrame(made.snapshot, rows)


def one(record, **changes):
    """The policy's result for a one-row snapshot of ``record``, with the row's fields replaced."""
    made = frame(1, [record])
    row = dataclasses.replace(made.observations[0], **changes)
    return policy.interpret_row(made.snapshot, row)


def reduce(*frames):
    return reduce_history(POLICY_MANIFEST, {policy.POLICY: policy.interpret_row}, "openrouter", tuple(frames))


def by_id(reduction):
    return {offer.offer_key.exact_provider_catalog_id: offer for offer in reduction.offers}


def amounts(emitted_or_state):
    state = getattr(emitted_or_state, "state", emitted_or_state)
    (group,) = state.price_groups
    return {component.dimension.kind: component.amount for component in group.components}


IN, OUT = DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS
MODEL = {"id": "m", "pricing": {"prompt": "0.000001", "completion": "0.000002"}}


# ---------------------------------------------------------------------------
# The type-preserving writer and comparison (AM-11 §1, §5)

class JsonTextTests(unittest.TestCase):
    def test_golden_text(self):
        value = {"b": [1, Decimal("0.50"), "0.50", True, None, {"z": 0, "a": Decimal("-0E+3")}], "a": "é\"\n",
                 "c": Decimal("1.2E+30"), "d": -7, "e": Decimal("0.0000012345678901234567890123456789")}
        self.assertEqual(policy.json_text(value),
                         '{"a":"\\u00e9\\"\\n","b":[1e0,5e-1,"0.50",true,null,{"a":0,"z":0}],"c":1.2e30,"d":-7e0,'
                         '"e":1.2345678901234567890123456789e-6}')
        self.assertEqual(policy.json_text({}), "{}")
        self.assertEqual(policy.json_text([]), "[]")
        self.assertEqual(policy.json_text(()), "[]")

    def test_text_reads_back_with_every_type_kept(self):
        rng = random.Random(4)

        def value(depth):
            roll = rng.random()
            if depth and roll < 0.2:
                return [value(depth - 1) for _ in range(rng.randint(0, 3))]
            if depth and roll < 0.4:
                return {rng.choice(["a", "b", "é", "", "x y", '"']): value(depth - 1) for _ in range(rng.randint(0, 3))}
            return rng.choice([None, True, False, 0, 1, -3, 10 ** 30, "0", "1", "", "true", "null", Decimal("0"),
                               Decimal("1.50"), Decimal("-2E-9"), Decimal("7E+40"), Decimal("0.000")])
        for _ in range(300):
            original = value(3)
            read = json.loads(policy.json_text(original), parse_float=Decimal)
            self.assertTrue(policy.same_json(original, read), (original, read))

    def test_ambient_decimal_context_does_not_matter(self):
        value = {"p": Decimal("0.0000012345678901234567890123456789"), "q": 10 ** 40}
        expected = policy.json_text(value)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(policy.json_text(value), expected)
            self.assertTrue(policy.same_json(value, json.loads(expected, parse_float=Decimal)))

    def test_values_that_are_not_json_raise(self):
        for bad in (b"x", {1: "a"}, {"a": {2: 1}}, [object()], {"a": 1.5}, {1, 2}, T0):
            with self.assertRaises(TypeError): policy.json_text(bad)
        for bad in (Decimal("NaN"), Decimal("Infinity")):
            with self.assertRaises(ValueError): policy.json_text([bad])


class SameJsonTests(unittest.TestCase):
    def test_is12_numbers_compare_by_decimal_value(self):
        for first, second in ((Decimal("0"), 0), (Decimal("0E+6"), 0), (1, Decimal("1.000")), (10 ** 30, Decimal("1E+30")),
                              (Decimal("-0"), 0)):
            self.assertTrue(policy.same_json(first, second), (first, second))
            self.assertTrue(policy.same_json(second, first), (first, second))
        self.assertFalse(policy.same_json(1, Decimal("1.0001")))

    def test_is13_categories_never_mix(self):
        values = [0, "0", False, None, {}, [], 1, "1", True, "", "true", "null", {"a": 0}, [0]]
        for i, first in enumerate(values):
            for j, second in enumerate(values):
                self.assertEqual(policy.same_json(first, second), i == j, (first, second))
        for other in ((1,), b"a", T0):                                           # not a JSON category at all
            self.assertFalse(policy.same_json(other, other), other)

    def test_objects_need_the_same_keys_and_arrays_the_same_order(self):
        self.assertTrue(policy.same_json({"a": [1, {"b": "x"}], "c": None}, {"c": None, "a": [Decimal("1"), {"b": "x"}]}))
        self.assertFalse(policy.same_json({"a": 1}, {"a": 1, "b": None}))
        self.assertFalse(policy.same_json({"a": 1, "b": None}, {"a": 1}))
        self.assertFalse(policy.same_json({"a": 1}, {"b": 1}))
        self.assertFalse(policy.same_json([1, 2], [2, 1]))
        self.assertFalse(policy.same_json([1], [1, 1]))
        self.assertFalse(policy.same_json([1, 1], [1]))
        self.assertFalse(policy.same_json({"a": {"b": [1, "2"]}}, {"a": {"b": [1, 2]}}))

    def test_ambient_decimal_context_does_not_matter(self):
        with localcontext() as context:
            context.prec = 1
            self.assertFalse(policy.same_json(Decimal("1.0001"), Decimal("1.0002")))
            self.assertTrue(policy.same_json(Decimal("1.00010"), Decimal("1.0001")))


# ---------------------------------------------------------------------------
# Row consistency (AM-11)

class RowConsistencyTests(unittest.TestCase):
    def assert_inconsistent(self, result, reason):
        self.assertEqual((result.outcome, result.reason, result.emitted, result.policy),
                         (OO.ROW_INCONSISTENT, reason, (), policy.POLICY))

    def test_a_row_as_the_parser_wrote_it_is_consistent(self):
        for row in fixture_frame().observations:
            self.assertIsNone(policy.inconsistency(fixture_frame().snapshot, row), row.offering_id)

    def test_is1_each_column_is_compared(self):
        self.assert_inconsistent(one(MODEL, input_per_million=Decimal("1.1")), "openrouter_input_column_mismatch")
        self.assert_inconsistent(one(MODEL, input_per_million=None), "openrouter_input_column_mismatch")
        self.assert_inconsistent(one(MODEL, output_per_million=Decimal("3")), "openrouter_output_column_mismatch")
        self.assert_inconsistent(one(MODEL, output_per_million=None), "openrouter_output_column_mismatch")
        self.assert_inconsistent(one({"id": "m", "pricing": {"prompt": None}}, input_per_million=Decimal("0")),
                                 "openrouter_input_column_mismatch")          # None equals only None
        self.assert_inconsistent(one({"id": "m"}, output_per_million=Decimal("0")),
                                 "openrouter_output_column_mismatch")
        self.assert_inconsistent(one(MODEL, input_per_million=Decimal("1.1"), output_per_million=Decimal("3")),
                                 "openrouter_input_column_mismatch")          # the first disagreement is reported
        self.assertEqual(one(MODEL, input_per_million=Decimal("1.000"), output_per_million=2).outcome,
                         OO.INTERPRETED)                                       # by Decimal value
        for column in (True, "1", "1.0", False):                             # U4 review, survivor 2
            self.assert_inconsistent(one(MODEL, input_per_million=column), "openrouter_input_column_mismatch")
            self.assert_inconsistent(one(MODEL, output_per_million=column), "openrouter_output_column_mismatch")

    def test_the_raw_id_must_be_the_rows(self):
        self.assert_inconsistent(one(MODEL, offering_id="M"), "openrouter_offering_id_mismatch")
        self.assert_inconsistent(one(MODEL, offering_id="m:free"), "openrouter_offering_id_mismatch")

    def test_unsupported_pricing_is_compared_by_category(self):
        record = {"id": "m", "pricing": {"prompt": "0", "request": "0.01", "tiers": [1, {"a": None}], "flag": True}}
        self.assertEqual(one(record).outcome, OO.PARTIAL)
        good = {"request": "0.01", "tiers": [1, {"a": None}], "flag": True}
        self.assertEqual(one(record, conditions=dict(good, tiers=[Decimal("1.0"), {"a": None}])).outcome, OO.PARTIAL)
        for bad in (dict(good, request=Decimal("0.01")),                       # IS-13: a number for a string
                    dict(good, flag=1), dict(good, tiers=[{"a": None}, 1]), dict(good, tiers=[1, {"a": 0}]),
                    {"request": "0.01", "tiers": [1, {"a": None}]}, dict(good, extra=None), {},
                    dict(good, prompt="0")):
            self.assert_inconsistent(one(record, conditions=bad), "openrouter_unsupported_pricing_mismatch")

    def test_is12_a_retained_decimal_zero_equals_the_parsers_int_zero(self):
        record = {"id": "m", "pricing": {"prompt": 0, "completion": 0, "request": 0}}
        row = frame(1, [record]).observations[0]
        self.assertIs(type(row.source_record["pricing"]["request"]), int)
        stored = {"id": "m", "pricing": {"prompt": Decimal("0"), "completion": Decimal("0"), "request": Decimal("0")}}
        result = one(record, source_record=stored, conditions={"request": Decimal("0")})
        self.assertEqual(result.outcome, OO.INTERPRETED)
        self.assertEqual(result, one(record, source_record=stored, conditions={"request": 0}))
        self.assertEqual(result.emitted[0].state.content_digest, one(record).emitted[0].state.content_digest)

    def test_a_raw_record_the_parser_rejects(self):
        for raw in ({"id": "m", "pricing": []}, {"id": "m", "pricing": "free"}, {"id": ""}, {"id": 5}, {}):
            self.assert_inconsistent(one(MODEL, source_record=raw, input_per_million=None, output_per_million=None),
                                     "openrouter_rederivation_rejected")

    def test_an_advertised_quote_is_never_expected(self):
        basis = AdvertisedQuoteBasis("s", "list", "USD", "1M tokens", "base", None, "p", "k")
        quote = AdvertisedTokenQuote(basis, Decimal("1"), Decimal("2"))
        self.assert_inconsistent(one(MODEL, advertised_quote=quote), "openrouter_unexpected_advertised_quote")

    def test_is2_a_malformed_raw_value_stored_as_none_is_consistent(self):
        for raw, text in (("not-money", '"not-money"'), ("-1", '"-1"'), (-1, "-1e0"), ("NaN", '"NaN"'), (True, "true"),
                          ([1], "[1e0]"), ({"usd": "1"}, '{"usd":"1"}'), ("", '""'),
                          ("1e999999999999999999", '"1e999999999999999999"')):
            result = one({"id": "m", "pricing": {"prompt": raw, "completion": "0.000002"}})
            self.assertEqual(result.outcome, OO.PARTIAL, raw)
            self.assertEqual(amounts(result.emitted[0]), {IN: malformed(text), OUT: known(Decimal("2"))}, raw)

    def test_is8_the_one_row_text_is_never_compared_with_total_count(self):
        records = [dict(MODEL, id=name) for name in ("a", "b", "c")]
        made = frame(1, records)
        self.assertEqual(made.snapshot.source.metadata["total_count"], 3)
        seen = []
        real = parser.parse_catalog

        def recording(text, *, observed_at, source):
            seen.append((text, observed_at, source))
            return real(text, observed_at=observed_at, source=source)
        with mock.patch.object(policy, "parse_catalog", recording):
            result = reduce(made)
        self.assertEqual([s.outcome for s in result.snapshots], [SO.INTERPRETED])
        self.assertEqual([text for text, _, _ in seen],
                         ['{"data":[{"id":"%s","pricing":{"completion":"0.000002","prompt":"0.000001"}}]}' % name
                          for name in ("a", "b", "c")])
        self.assertEqual([(at, src) for _, at, src in seen], [(T0 + DAY, made.snapshot.source)] * 3)   # AM-11 §2

    def test_the_parser_is_given_the_rows_own_observation_time(self):
        made = frame(1, [MODEL], observed_at=T0 + DAY - HOUR)
        with mock.patch.object(policy, "parse_catalog", wraps=parser.parse_catalog) as spy:
            policy.interpret_row(made.snapshot, made.observations[0])
        spy.assert_called_once()
        self.assertEqual(spy.call_args.kwargs, {"observed_at": T0 + DAY - HOUR, "source": made.snapshot.source})

    def test_unexpected_errors_propagate(self):
        with self.assertRaises(TypeError): one(MODEL, source_record={"id": "m", "extra": {1, 2}})
        with self.assertRaises(TypeError): one(MODEL, source_record={"id": "m", "extra": 1.5})
        with mock.patch.object(policy, "parse_catalog", side_effect=LookupError("parser bug")):
            with self.assertRaises(LookupError): one(MODEL)

    def test_ambient_decimal_context_does_not_matter(self):
        made = fixture_frame()
        expected = [policy.interpret_row(made.snapshot, row) for row in made.observations]
        with localcontext() as context:
            context.prec = 2
            self.assertEqual([policy.interpret_row(made.snapshot, row) for row in made.observations], expected)


# ---------------------------------------------------------------------------
# Projection (G.1; PR-1 policy-level parts)

def value_text(state, value='["n"]'):
    return ('["r","Value",[["state",["e","%s"]],["value",%s],["raw",["n"]],["pointer",["n"]],["field_class",["n"]],'
            '["reason",["n"]]]]' % (state, value))


def component_text(dimension, amount):
    unit = value_text("KNOWN", '["r","BillingUnit",[["kind",["s","token"]],["quantity",["d","1e6"]]]]')
    return ('["a",[["r","Dimension",[["kind",["e","%s"]],["other",["n"]]]],["e","LIST"],%s,%s,%s]]'
            % (dimension, amount, value_text("KNOWN", '["s","USD"]'), unit))


APPLICABILITY_TEXT = '["r","Applicability",[' + ",".join(
    '["%s",%s]' % (name, value_text("NOT_REPRESENTED")) for name in (
        "execution_mode", "service_tier", "pricing_variant", "context_band", "region", "data_retention")) + (
    ',["time_restriction",["r","TimeRestriction",[["kind",["e","NO_DECLARED_RESTRICTION"]],["start",["n"]],'
    '["end",["n"]],["raw_text",["n"]],["pointer",["n"]],["reason",["n"]]]]]]]')
EXTENDED_CONTENT = ('["a",[["a",[["a",[' + APPLICABILITY_TEXT + ',["a",['
                    + component_text("INPUT_TOKENS", value_text("NULL")) + ","
                    + component_text("OUTPUT_TOKENS", value_text("MISSING"))
                    + ']]]]]],["a",[]],["a",[]],["a",[]],["a",[]],["a",[]]]]')
OFFER_IDS = {
    "example/model": "mpwo1:d39c1d59972b0555f06bca2585ef24a5b1f55e1438ba57929d46483fca9fce30",
    "example/model:free": "mpwo1:99033b265b29aed9d74c1f825a7fb9b9807bfa491ef2b25337697077e86fa637",
    "example/model:extended": "mpwo1:58c51ab9bb5850f95e4b94d78de18d0999b3844c81afd490d9c97b8be04f6a58",
    "Example/Model": "mpwo1:d26665bcb74516471d82087386d4809b59b2d31c0396337e58993597057c3c6f",
    "example/unknown": "mpwo1:87328a0b40e6779ff41c3fd85df2838504b8d757e899069c1c8a1c3b22e4d6a9"}
CONTENT_DIGESTS = {
    "example/model": "cd6ecb4904d6cac18843841b6aa3320f5dfadf2d26017784c131df40f43fc49b",
    "example/model:free": "f6ee0d817cf5be1bfa7585129492dd30682fec6e797a25f34760e6daf9521ecd",
    "example/model:extended": "825569e126a3ccc65b0c6ce90242b04d8d23302b349608066d3ab77c6e7ed379",
    "Example/Model": "b64bd3a3ab61d0bf69a135cb47e67d676db5a06937f49574a890078c24b027b4",
    "example/unknown": "d7dcf7a0f6ea566d93bda8440567bacef5953338b2a52fd829fc0a788e6c119e"}
FIXTURE_SEMANTIC_DIGEST = "937412cb8a7da116d3b39b5a5a489f4dd839fbda87830561243149a570af391b"


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.frame = fixture_frame()
        self.results = {row.offering_id: policy.interpret_row(self.frame.snapshot, row)
                        for row in self.frame.observations}

    def test_pr1_outcomes_and_amount_states(self):
        self.assertEqual({name: result.outcome for name, result in self.results.items()},
                         {"example/model": OO.INTERPRETED, "example/model:free": OO.INTERPRETED,
                          "example/model:extended": OO.PARTIAL, "Example/Model": OO.INTERPRETED,
                          "example/unknown": OO.PARTIAL})
        got = {name: amounts(result.emitted[0]) for name, result in self.results.items()}
        self.assertEqual(got, {
            "example/model": {IN: known(Decimal("1.2345678901234567890123456789")), OUT: known(Decimal("4.5"))},
            "example/model:free": {IN: known(Decimal("0")), OUT: known(Decimal("0"))},
            "example/model:extended": {IN: null(), OUT: missing()},
            "Example/Model": {IN: known(Decimal("1")), OUT: known(Decimal("2"))},
            "example/unknown": {IN: missing(), OUT: missing()}})
        for result in self.results.values():
            self.assertIsNone(result.reason)
            self.assertEqual(result.policy, PolicyRef("mpw-offers-openrouter", 1))

    def test_amount_states_follow_the_raw_row(self):
        cases = [({}, missing(), missing()), ({"pricing": {}}, missing(), missing()),
                 ({"pricing": {"prompt": None, "completion": None}}, null(), null()),
                 ({"pricing": {"completion": "0"}}, missing(), known(Decimal("0"))),
                 ({"pricing": {"prompt": 0, "completion": "x"}}, known(Decimal("0")), malformed('"x"'))]
        for extra, first, second in cases:
            result = one(dict({"id": "m"}, **extra))
            self.assertEqual(amounts(result.emitted[0]), {IN: first, OUT: second}, extra)
            self.assertEqual(result.outcome, OO.INTERPRETED if first.is_known and second.is_known else OO.PARTIAL)

    def test_identity_is_the_exact_offering_id(self):
        for name, result in self.results.items():
            (emitted,) = result.emitted
            self.assertEqual(emitted.key, OfferKey(IDENTITY_SCHEME, "openrouter", "openrouter.api", name, None))
            self.assertEqual(emitted.state.offer_id, offer_id(emitted.key))
        ids = {name: result.emitted[0].state.offer_id for name, result in self.results.items()}
        self.assertEqual(len(set(ids.values())), 5)                              # suffix and case variants are distinct
        self.assertEqual(ids, OFFER_IDS)

    def test_one_group_with_two_list_rates_in_usd_per_million_tokens(self):
        for result in self.results.values():
            state = result.emitted[0].state
            (group,) = state.price_groups
            self.assertEqual(group.applicability, Applicability.unrepresented())
            self.assertEqual([c.dimension.kind for c in group.components], [IN, OUT])
            for component in group.components:
                self.assertIsNone(component.dimension.other)
                self.assertIs(component.commercial_role, CommercialRole.LIST)
                self.assertEqual(component.currency, known("USD"))
                self.assertEqual(component.unit, known(BillingUnit("token", 1000000)))
            self.assertEqual((state.conditions, state.eligibility, state.usage_limits, state.program_references),
                             ((), (), (), ()))

    def test_every_other_pricing_key_is_uninterpreted_terms_possible(self):
        fields = {name: [(f.field_path, f.field_class, f.tagged_value.tree) for f in result.emitted[0].state.uninterpreted]
                  for name, result in self.results.items()}
        self.assertEqual(fields.pop("example/model"), [
            ('$.pricing["discount"]', FieldClass.TERMS_POSSIBLE, ("o", (("batch_only", ("b", True)),))),
            ('$.pricing["image"]', FieldClass.TERMS_POSSIBLE, ("s", "0.02")),
            ('$.pricing["input_cache_read"]', FieldClass.TERMS_POSSIBLE, ("s", "0.0000002")),
            ('$.pricing["request"]', FieldClass.TERMS_POSSIBLE, ("s", "0.01"))])
        self.assertEqual(set(map(tuple, fields.values())), {()})
        odd = one({"id": "m", "pricing": {"prompt": "0", "completion": "0", "a\"b": 0, "é": None, "": [], "x.y": "0"}})
        self.assertEqual([(f.field_path, f.tagged_value.tree) for f in odd.emitted[0].state.uninterpreted],
                         [('$.pricing[""]', ("a", ())), ('$.pricing["\\u00e9"]', ("n",)),
                          ('$.pricing["a\\"b"]', ("d", "0")), ('$.pricing["x.y"]', ("s", "0"))])
        self.assertEqual({f.field_class for f in odd.emitted[0].state.uninterpreted}, {FieldClass.TERMS_POSSIBLE})

    def test_only_pricing_is_read(self):
        base = one(MODEL).emitted[0].state.content_digest
        noisy = dict(MODEL, context_length=128000, expiration_date="2026-12-01", top_provider={"is_moderated": True},
                     canonical_slug="other", architecture={"modality": "text"})
        self.assertEqual(one(noisy).emitted[0].state.content_digest, base)
        self.assertNotEqual(one({"id": "m", "pricing": dict(MODEL["pricing"], request="0")}).emitted[0].state.content_digest,
                            base)
        self.assertNotEqual(one({"id": "m", "pricing": dict(MODEL["pricing"], prompt="0.0000011")}).emitted[0]
                            .state.content_digest, base)
        self.assertNotEqual(one({"id": "m", "pricing": dict(MODEL["pricing"], completion=None)}).emitted[0]
                            .state.content_digest, base)

    def test_display_name(self):
        self.assertEqual({name: result.emitted[0].display_name for name, result in self.results.items()},
                         {"example/model": known("Example Model"), "example/model:free": missing(),
                          "example/model:extended": missing(), "Example/Model": missing(),
                          "example/unknown": missing()})
        for raw, expected in ((None, null()), ("", known("")), (5, malformed("5e0")), (["a"], malformed('["a"]'))):
            self.assertEqual(one(dict(MODEL, name=raw)).emitted[0].display_name, expected)

    def test_evidence_and_provenance(self):
        made = frame(3, [MODEL], observed_at=T0 + 3 * DAY - HOUR)
        result = policy.interpret_row(made.snapshot, made.observations[0])

        def ref(path):
            return EvidenceRef(EvidenceKind.FEED_OBSERVATION, 3, "m", "openrouter", acquisition.OPENROUTER_CATALOG_URL,
                               "openrouter-models-v1", path, T0 + 3 * DAY - HOUR)
        self.assertEqual(result.evidence, ref("$"))
        (group,) = result.emitted[0].state.price_groups
        origin = Origin(OriginKind.DERIVED, "usd_per_token_to_usd_per_million")
        self.assertEqual([c.provenance for c in group.components], [
            ProvenanceRecord((ref("$.pricing.prompt"),), origin, policy.POLICY, None, "openrouter.v1.prompt", ()),
            ProvenanceRecord((ref("$.pricing.completion"),), origin, policy.POLICY, None, "openrouter.v1.completion", ())])
        absent = one({"id": "m"})
        self.assertEqual([c.provenance.evidence[0].field_path for c in absent.emitted[0].state.price_groups[0].components],
                         ["$.pricing.prompt", "$.pricing.completion"])

    def test_golden_content(self):
        digests = {name: result.emitted[0].state.content_digest for name, result in self.results.items()}
        self.assertEqual(digests, CONTENT_DIGESTS)
        state = self.results["example/model:extended"].emitted[0].state
        text = encode_tagged(content_tree(
            price_groups=state.price_groups, conditions=state.conditions, eligibility=state.eligibility,
            usage_limits=state.usage_limits, program_references=state.program_references,
            uninterpreted=state.uninterpreted))
        self.assertEqual(text, EXTENDED_CONTENT)
        self.assertEqual(state.content_digest, digest("mpw-content-v1", content_tree(
            price_groups=state.price_groups, uninterpreted=(), conditions=(), eligibility=(), usage_limits=(),
            program_references=())))

    def test_inputs_are_not_mutated_and_results_are_detached(self):
        made = fixture_frame()
        row = made.observations[0]
        before = (json.dumps(row.source_record, sort_keys=True), json.dumps(row.conditions, sort_keys=True))
        result = policy.interpret_row(made.snapshot, row)
        digest = result.emitted[0].state.content_digest
        self.assertEqual((json.dumps(row.source_record, sort_keys=True), json.dumps(row.conditions, sort_keys=True)), before)
        row.conditions["discount"]["batch_only"] = False
        row.source_record["pricing"]["discount"]["batch_only"] = False
        self.assertEqual(result.emitted[0].state.uninterpreted[0].tagged_value.tree, ("o", (("batch_only", ("b", True)),)))
        self.assertEqual(result.emitted[0].state.content_digest, digest)

    def test_the_result_depends_on_the_snapshot_only_through_its_source(self):       # R14
        first = frame(1, [MODEL, {"id": "n", "pricing": {"prompt": "x"}}])
        later = frame(9, [MODEL, {"id": "n", "pricing": {"prompt": "x"}}, {"id": "o"}], at=T0 + 40 * DAY)
        for a, b in zip(first.observations, later.observations):
            x, y = policy.interpret_row(first.snapshot, a), policy.interpret_row(later.snapshot, b)
            self.assertEqual((x.outcome, x.reason, [(e.key, e.state.content_digest, e.display_name) for e in x.emitted]),
                             (y.outcome, y.reason, [(e.key, e.state.content_digest, e.display_name) for e in y.emitted]))


# ---------------------------------------------------------------------------
# Declarations (AM-3 §1–§2, AM-9 §3, AM-10 §1; P17)

class DeclarationTests(unittest.TestCase):
    def test_policy_ref_is_the_manifests(self):
        (binding,) = [b for b in POLICY_MANIFEST.bindings if b.binding_id == "openrouter.api.v1"]
        self.assertEqual(policy.POLICY, binding.policy)
        self.assertEqual(policy.POLICY, PolicyRef("mpw-offers-openrouter", 1))
        declaration = declaration_for(POLICY_MANIFEST, policy.POLICY)
        self.assertIs(declaration.posture, PolicyPosture.INTERPRETING)
        self.assertEqual((declaration.discriminator_kinds, declaration.emissions), ((), ()))
        self.assertEqual(OPENROUTER_ACQUISITION_CONTRACT, "openrouter-models-v1")
        self.assertEqual(production_policies()[policy.POLICY], policy.interpret_row)

    def test_static_declarations(self):
        self.assertEqual((policy.SELLER_ID, policy.CHANNEL_ID), ("openrouter", "openrouter.api"))
        self.assertEqual(policy.PRIMARY_SCOPE, (DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS))
        self.assertEqual((policy.BILLING_SCOPE_ROOT, policy.BILLING_SCOPE_COMPLETE), ("$.pricing", True))
        self.assertIs(policy.BILLING_SCOPE_COMPLETE, True)
        self.assertEqual(policy.CHARGE_POSSIBLE_FIELD_PATHS, ())                 # AM-9 §3
        self.assertEqual(policy.APPLICABILITY_REQUIREMENTS, ("execution_mode", "service_tier"))
        self.assertEqual(policy.SUPPORTED_SCENARIOS, ())
        fields = {field.name for field in dataclasses.fields(Applicability)}
        self.assertLessEqual(set(policy.APPLICABILITY_REQUIREMENTS), fields)

    def test_no_emitted_field_is_ever_charge_possible(self):
        rng = random.Random(7)
        for _ in range(50):
            pricing = {rng.choice(["request", "image", "discount", "web_search", "x"]):
                       rng.choice(["0", 0, None, {"a": 1}, [1], True, "free"]) for _ in range(3)}
            result = one({"id": "m", "pricing": pricing})
            self.assertEqual({f.field_class for f in result.emitted[0].state.uninterpreted} - {FieldClass.TERMS_POSSIBLE},
                             set())
            self.assertEqual(len(result.emitted[0].state.uninterpreted), len(pricing))


# ---------------------------------------------------------------------------
# Through the reducer and the entry points (IS-1, IS-3, IS-4)

class HistoryTests(unittest.TestCase):
    def test_is1_one_inconsistent_row_does_not_stop_the_others(self):
        made = changed(fixture_frame(), "Example/Model", input_per_million=Decimal("1.5"))
        result = reduce(made)
        (item,) = result.snapshots
        self.assertEqual(item.outcome, SO.PARTIALLY_INTERPRETED)
        self.assertEqual([(ref.offering_id, why) for ref, why in item.affected],
                         [("Example/Model", "openrouter_input_column_mismatch")])
        self.assertEqual(sorted(by_id(result)), ["example/model", "example/model:extended", "example/model:free",
                                                 "example/unknown"])
        self.assertEqual({o.presence for o in result.offers}, {Presence.PRESENT})

    def test_is4_no_fallback_to_an_older_valid_occurrence(self):
        good = fixture_frame(1)
        bad = changed(fixture_frame(2), "example/model", conditions={})
        result = reduce(good, bad)
        offer = by_id(result)["example/model"]
        self.assertIs(offer.presence, Presence.LATEST_ROW_INCONSISTENT)
        self.assertEqual([(o.first_snapshot_id, o.last_snapshot_id, o.close_reason) for o in offer.occurrences],
                         [(1, 1, CloseReason.UNINTERPRETABLE)])
        report = interpret_frames({"openrouter": (good, bad)}, now=T0 + 2 * DAY)
        evaluation = {e.offer_id: e for e in report.evaluations}[offer.offer_id]
        self.assertEqual((evaluation.status.current, evaluation.status.primary_reason, evaluation.freshness,
                          evaluation.group_states), (False, NotCurrentReason.LATEST_ROW_INCONSISTENT, None, ()))
        self.assertEqual(sum(e.status.current for e in report.evaluations), 4)

    def test_is3_total_count_is_checked_before_any_row(self):
        records = json.loads(FIXTURE.read_text(encoding="utf-8"))["data"]
        with mock.patch.object(policy, "parse_catalog", side_effect=AssertionError("policy code ran")):
            mismatch = reduce(frame(1, records, count=4))
            invalid = reduce(frame(1, records, count=Decimal("5.5")))
        self.assertEqual([(s.outcome, s.inconsistency_reason) for s in mismatch.snapshots + invalid.snapshots],
                         [(SO.SNAPSHOT_INCONSISTENT, SnapshotInconsistencyReason.TOTAL_COUNT_MISMATCH),
                          (SO.SNAPSHOT_INCONSISTENT, SnapshotInconsistencyReason.TOTAL_COUNT_INVALID)])
        self.assertEqual((mismatch.offers, invalid.offers), ((), ()))

    def test_a_price_change_closes_the_occurrence(self):
        cheaper = {"id": "m", "pricing": {"prompt": "0.0000005", "completion": "0.000002"}}
        result = reduce(frame(1, [MODEL]), frame(2, [MODEL]), frame(3, [cheaper]), frame(4, []), frame(5, [cheaper]))
        (offer,) = result.offers
        self.assertEqual([(o.first_snapshot_id, o.last_snapshot_id, o.close_reason, o.presence_episode,
                           amounts(o.state)[IN].value) for o in offer.occurrences],
                         [(1, 2, CloseReason.CONTENT_CHANGED, 0, Decimal("1")),
                          (3, 3, CloseReason.ABSENT, 0, Decimal("0.5")), (5, 5, CloseReason.OPEN, 1, Decimal("0.5"))])

    def test_states_that_differ_only_in_number_spelling_are_one_occurrence(self):
        first = {"id": "m", "pricing": {"prompt": "0.000001", "completion": 0.000002, "request": 0}}
        second = {"id": "m", "pricing": {"prompt": 1e-6, "completion": "2.0e-6", "request": 0.0}}
        third = {"id": "m", "pricing": {"prompt": 1e-6, "completion": "2.0e-6", "request": "0"}}
        (offer,) = reduce(frame(1, [first]), frame(2, [second]), frame(3, [third])).offers
        self.assertEqual([(o.first_snapshot_id, o.last_snapshot_id) for o in offer.occurrences], [(1, 2), (3, 3)])

    def test_an_unchanged_row_is_not_checked_again(self):
        frames = (frame(1, [MODEL, {"id": "n"}]), frame(2, [MODEL, {"id": "n", "pricing": {}}]), frame(3, [MODEL]))
        with mock.patch.object(policy, "parse_catalog", wraps=parser.parse_catalog) as spy:
            result = reduce(*frames)
        self.assertEqual(spy.call_count, 3)                                      # m once; n twice
        self.assertEqual([len(o.occurrences) for o in result.offers], [1, 1])


class EntryPointTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.connection = storage.open_database(os.path.join(self.directory.name, "a.sqlite"))
        self.addCleanup(self.connection.close)

    def write(self, at, records=None):
        records = json.loads(FIXTURE.read_text(encoding="utf-8"))["data"] if records is None else records
        made = source(len(records))
        parsed = parser.parse_catalog(json.dumps({"data": records}), observed_at=at, source=made)
        self.assertTrue(parsed.accepted)
        storage.write_snapshot(self.connection, provider="openrouter", started_at=at, completed_at=at, source=made,
                               observations=parsed.observations)

    def test_pr1_fixture_through_storage(self):
        self.write(T0)
        report = read_offers(self.connection, providers=("openrouter",), now=T0 + HOUR)
        (reduction,) = report.reductions
        self.assertEqual([(s.outcome, s.policy, [o.outcome for o in s.observations]) for s in reduction.snapshots],
                         [(SO.INTERPRETED, policy.POLICY, [OO.INTERPRETED, OO.INTERPRETED, OO.PARTIAL, OO.INTERPRETED,
                                                           OO.PARTIAL])])
        offers = {o.offer_key.exact_provider_catalog_id: o for o in report.offers}
        self.assertEqual({name: offer.offer_id for name, offer in offers.items()}, OFFER_IDS)
        self.assertEqual({name: offer.last_known_occurrence.content_digest for name, offer in offers.items()},
                         CONTENT_DIGESTS)                                        # storage's Decimals change nothing
        self.assertEqual(offers["example/model"].model_ref.display_name, known("Example Model"))
        self.assertEqual([(e.status.current, e.freshness.category.name, e.freshness.state.name,
                           [s.name for s in e.group_states]) for e in report.evaluations],
                         [(True, "LIVE_FEED", "FRESH", ["NO_DECLARED_RESTRICTION"])] * 5)
        self.assertEqual(report.semantic_digest, FIXTURE_SEMANTIC_DIGEST)
        stale = read_offers(self.connection, providers=("openrouter",), now=T0 + 2 * DAY)
        self.assertEqual(stale.semantic_digest, report.semantic_digest)
        self.assertEqual({e.status.primary_reason for e in stale.evaluations}, {NotCurrentReason.STALE})

    def test_storage_and_direct_frames_agree_on_content(self):
        self.write(T0 + DAY)
        stored = read_offers(self.connection, providers=("openrouter",), now=T0 + DAY)
        direct = interpret_frames({"openrouter": (fixture_frame(1),)}, now=T0 + DAY)
        self.assertEqual([(o.offer_id, o.last_known_occurrence.content_digest, o.presence) for o in stored.offers],
                         [(o.offer_id, o.last_known_occurrence.content_digest, o.presence) for o in direct.offers])

    def test_history_through_storage(self):
        self.write(T0, [MODEL, {"id": "gone", "pricing": {"prompt": "0"}}])
        self.write(T0 + DAY, [dict(MODEL, pricing={"prompt": "0.000001", "completion": "0.000003"})])
        report = read_offers(self.connection, providers=("openrouter",), now=T0 + DAY)
        offers = {o.offer_key.exact_provider_catalog_id: o for o in report.offers}
        self.assertEqual({name: (offer.presence, [o.close_reason for o in offer.occurrences])
                          for name, offer in offers.items()},
                         {"m": (Presence.PRESENT, [CloseReason.CONTENT_CHANGED, CloseReason.OPEN]),
                          "gone": (Presence.ABSENT_FROM_LATEST, [CloseReason.ABSENT])})
        self.assertEqual({e.offer_id: e.status.current for e in report.evaluations},
                         {offers["m"].offer_id: True, offers["gone"].offer_id: False})

    def test_an_older_openrouter_snapshot_without_total_count_is_unsupported(self):   # J-5
        at = T0
        old = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL, {"acquisition_contract": "openrouter-models-v1"})
        parsed = parser.parse_catalog(json.dumps({"data": [MODEL]}), observed_at=at, source=old)
        storage.write_snapshot(self.connection, provider="openrouter", started_at=at, completed_at=at, source=old,
                               observations=parsed.observations)
        with mock.patch.object(policy, "parse_catalog", side_effect=AssertionError("policy code ran")):
            report = read_offers(self.connection, providers=("openrouter",), now=at)
        self.assertEqual([s.outcome for s in report.reductions[0].snapshots], [SO.UNSUPPORTED_SOURCE])
        self.assertEqual(report.offers, ())


if __name__ == "__main__":
    unittest.main()

"""Gate 1b U6b: classification and fact records (C.9; AM-4, AM-7 §5, AM-15 §4)."""

import dataclasses
import unittest
from datetime import datetime, timezone

from model_price_watcher.offers.canonical import encode_tagged, tag
from model_price_watcher.offers.model import (
    PROGRAM_APPLICABILITY_UNRESOLVED, Classification, ClassificationKind, Dimension, DimensionKind,
    ProgramReferenceKind, UnresolvedProgramFact, ZeroRateFact, dimension_sort_key,
)
from model_price_watcher.offers.values import EvidenceKind, EvidenceRef

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
K = ClassificationKind
OFFER = "mpwo1:" + "a" * 64
REF = EvidenceRef(EvidenceKind.FEED_OBSERVATION, 3, "m", "test", "https://example.test/c", None, "$", T0)
IN, OUT = Dimension(DimensionKind.INPUT_TOKENS, None), Dimension(DimensionKind.OUTPUT_TOKENS, None)
CACHED = Dimension(DimensionKind.CACHED_INPUT_READ, None)
OTHER_A, OTHER_B = Dimension(DimensionKind.OTHER, "a"), Dimension(DimensionKind.OTHER, "b")


def classification(**replaced):
    fields = dict(kind=K.BATCH, offer_id=OFFER, occurrence_index=0, group_index=1, rule_id="cls.batch",
                  rule_version=1, justification=(REF,),
                  depends_on=("$.price_groups[1].applicability.execution_mode",))
    fields.update(replaced)
    return Classification(**fields)


def fact(**replaced):
    fields = dict(offer_id=OFFER, occurrence_index=0, group_index=0, zero_dimensions=(IN,),
                  nonzero_known_dimensions=(CACHED,), unresolved_required_dimensions=(OUT,))
    fields.update(replaced)
    return ZeroRateFact(**fields)


class ClassificationRecordTests(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual([m.name for m in K], ["NORMAL_LIST", "DISCOUNT", "PROMOTION", "TIME_LIMITED", "FREE",
                                               "BATCH", "SERVICE_TIER", "TIME_WINDOW"])
        self.assertEqual([m.value for m in K], [m.name.lower() for m in K])

    def test_a_classification_is_a_plain_record(self):
        made = classification()
        self.assertEqual([field.name for field in dataclasses.fields(made)],
                         ["kind", "offer_id", "occurrence_index", "group_index", "rule_id", "rule_version",
                          "justification", "depends_on"])
        with self.assertRaises(dataclasses.FrozenInstanceError): made.kind = K.FREE
        classification(kind=K.PROMOTION, group_index=None, depends_on=("$.program_references[0]",))
        classification(kind=K.FREE, group_index=0)
        classification(depends_on=("$.a", "$.b"), justification=(REF, REF))

    def test_classification_rules(self):
        for bad in [dict(occurrence_index=-1), dict(group_index=-1), dict(group_index=None),
                    dict(kind=K.PROMOTION), dict(kind=K.PROMOTION, group_index=0), dict(rule_id=" "),
                    dict(rule_version=0), dict(justification=()), dict(depends_on=()), dict(depends_on=("",)),
                    dict(depends_on=("$.b", "$.a")), dict(depends_on=("$.a", "$.a"))]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(ValueError): classification(**bad)
        for bad in [dict(kind="BATCH"), dict(offer_id=5), dict(occurrence_index="0"), dict(occurrence_index=True),
                    dict(group_index="1"), dict(group_index=True), dict(rule_id=None), dict(rule_version="1"),
                    dict(rule_version=True), dict(justification=[REF]), dict(justification=("x",)),
                    dict(depends_on=["$.a"]), dict(depends_on=(1,))]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(TypeError): classification(**bad)

    def test_golden_tagged_text(self):
        self.assertEqual(encode_tagged(tag(classification())), CLASSIFICATION_TEXT)
        self.assertIn('["group_index",["n"]]', encode_tagged(tag(classification(
            kind=K.PROMOTION, group_index=None, depends_on=("$.program_references[0]",)))))


class FactRecordTests(unittest.TestCase):
    def test_dimension_order(self):
        ordered = [IN, OUT, CACHED, Dimension(DimensionKind.CACHE_WRITE, None), Dimension(DimensionKind.REQUEST, None),
                   Dimension(DimensionKind.IMAGE, None), OTHER_A, OTHER_B]
        self.assertEqual(sorted(reversed(ordered), key=dimension_sort_key), ordered)
        self.assertEqual(dimension_sort_key(OTHER_B), (6, "b"))
        self.assertEqual(dimension_sort_key(IN), (0, ""))
        with self.assertRaises(TypeError): dimension_sort_key(DimensionKind.INPUT_TOKENS)

    def test_a_zero_rate_fact_is_a_plain_record(self):
        made = fact()
        self.assertEqual([field.name for field in dataclasses.fields(made)],
                         ["offer_id", "occurrence_index", "group_index", "zero_dimensions",
                          "nonzero_known_dimensions", "unresolved_required_dimensions"])
        fact(zero_dimensions=(IN, OUT, OTHER_A, OTHER_B), nonzero_known_dimensions=(),
             unresolved_required_dimensions=())
        with self.assertRaises(dataclasses.FrozenInstanceError): made.group_index = 1

    def test_fd19_a_zero_rate_fact_is_never_vacuous(self):
        with self.assertRaises(ValueError): fact(zero_dimensions=())
        with self.assertRaises(ValueError):
            fact(zero_dimensions=(), nonzero_known_dimensions=(IN,), unresolved_required_dimensions=(OUT,))

    def test_zero_rate_fact_rules(self):
        for bad in [dict(occurrence_index=-1), dict(group_index=-1), dict(zero_dimensions=(OUT, IN)),
                    dict(zero_dimensions=(IN, IN)), dict(zero_dimensions=(OTHER_B, OTHER_A)),
                    dict(nonzero_known_dimensions=(IN,)), dict(unresolved_required_dimensions=(CACHED,)),
                    dict(zero_dimensions=(IN, OUT)), dict(nonzero_known_dimensions=(CACHED, OUT))]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(ValueError): fact(**bad)
        for bad in [dict(offer_id=None), dict(occurrence_index="0"), dict(group_index=None), dict(group_index=True),
                    dict(zero_dimensions=[IN]), dict(zero_dimensions=("input",)),
                    dict(nonzero_known_dimensions=None), dict(unresolved_required_dimensions=[OUT])]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(TypeError): fact(**bad)

    def test_unresolved_program_fact(self):
        made = UnresolvedProgramFact(OFFER, 2, "spring", ProgramReferenceKind.CAMPAIGN)
        self.assertEqual([field.name for field in dataclasses.fields(made)],
                         ["offer_id", "occurrence_index", "reference", "kind"])
        self.assertEqual((made.code, PROGRAM_APPLICABILITY_UNRESOLVED),
                         ("program_applicability_unresolved",) * 2)
        campaign = ProgramReferenceKind.CAMPAIGN
        for bad in [(OFFER, -1, "spring", campaign), (OFFER, 0, " ", campaign)]:
            with self.subTest(bad=bad[1:3]), self.assertRaises(ValueError): UnresolvedProgramFact(*bad)
        for bad in [(5, 0, "spring", campaign), (OFFER, "0", "spring", campaign), (OFFER, 0, None, campaign),
                    (OFFER, 0, "spring", "CAMPAIGN")]:
            with self.subTest(bad=bad[1:]), self.assertRaises(TypeError): UnresolvedProgramFact(*bad)

    def test_golden_tagged_text(self):
        self.assertEqual(encode_tagged(tag(fact())), FACT_TEXT)
        self.assertEqual(encode_tagged(tag(UnresolvedProgramFact(OFFER, 2, "spring", ProgramReferenceKind.CAMPAIGN))),
                         PROGRAM_TEXT)


CLASSIFICATION_TEXT = (
    '["r","Classification",[["kind",["e","BATCH"]],["offer_id",["s","mpwo1:' + "a" * 64 + '"]],'
    '["occurrence_index",["d","0"]],["group_index",["d","1e0"]],["rule_id",["s","cls.batch"]],'
    '["rule_version",["d","1e0"]],["justification",["a",[["r","EvidenceRef",[["kind",["e","FEED_OBSERVATION"]],'
    '["snapshot_id",["d","3e0"]],["offering_id",["s","m"]],["snapshot_provider",["s","test"]],'
    '["source_location",["s","https://example.test/c"]],["source_contract",["n"]],["field_path",["s","$"]],'
    '["observed_at",["t","2026-11-01T12:00:00.000000Z"]]]]]]],'
    '["depends_on",["a",[["s","$.price_groups[1].applicability.execution_mode"]]]]]]')
FACT_TEXT = (
    '["r","ZeroRateFact",[["offer_id",["s","mpwo1:' + "a" * 64 + '"]],["occurrence_index",["d","0"]],'
    '["group_index",["d","0"]],'
    '["zero_dimensions",["a",[["r","Dimension",[["kind",["e","INPUT_TOKENS"]],["other",["n"]]]]]]],'
    '["nonzero_known_dimensions",["a",[["r","Dimension",[["kind",["e","CACHED_INPUT_READ"]],["other",["n"]]]]]]],'
    '["unresolved_required_dimensions",["a",[["r","Dimension",[["kind",["e","OUTPUT_TOKENS"]],["other",["n"]]]]]]]]]')
PROGRAM_TEXT = (
    '["r","UnresolvedProgramFact",[["offer_id",["s","mpwo1:' + "a" * 64 + '"]],["occurrence_index",["d","2e0"]],'
    '["reference",["s","spring"]],["kind",["e","CAMPAIGN"]]]]')


if __name__ == "__main__":
    unittest.main()

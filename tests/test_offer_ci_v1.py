"""Gate 1b U5: the Cheaper Inference v1 policy and its legacy event projection
(G.2; AM-6 §2, AM-8 §4, AM-9, AM-10 §1, AM-12, AM-13; PR-2 to PR-5, PR-7, PR-9 to PR-15)."""

import dataclasses
import json
import os
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from unittest import mock

from model_price_watcher import advertised_detection, detection, storage
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import SourceMetadata
from model_price_watcher.offers import changes_ci_v1, interpret
from model_price_watcher.offers.canonical import digest, encode_tagged, tag
from model_price_watcher.offers.identity import content_tree, offer_id
from model_price_watcher.offers.interpret import (
    interpret_frames, interpret_with, production_policies, production_projections, production_rules, read_offers,
    semantic_digest, semantic_tree,
)
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, ApplicabilityState, BillingUnit, ChangeAggregate, ChangeDirection, CloseReason,
    CommercialRole, Condition, Dimension, DimensionChange, DimensionKind, LegacyClearReason, LegacyEvent,
    NotCurrentReason, ObservationOutcome, ObservedPriceChange, OfferKey, PercentageStatus, Presence,
    SnapshotOutcome, TimeRestriction,
)
from model_price_watcher.offers.policies import ci_v1 as policy
from model_price_watcher.offers.policies import ci_v2
from model_price_watcher.offers.reduce import PolicyContractError, reduce_history
from model_price_watcher.offers.registry import POLICY_MANIFEST, PolicyPosture, RegistryError, declaration_for
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, missing, unknown,
)
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
DAY, HOUR = timedelta(days=1), timedelta(hours=1)
OO, SO, P, CR = ObservationOutcome, SnapshotOutcome, Presence, CloseReason
STREAM = legacy.STREAM_ID
V1 = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
V2 = SourceMetadata(legacy.SOURCE_URL, dict(legacy.SOURCE_METADATA))
IN, OUT = Dimension(DimensionKind.INPUT_TOKENS, None), Dimension(DimensionKind.OUTPUT_TOKENS, None)
CODE = {policy.POLICY: policy.interpret_row, ci_v2.POLICY: ci_v2.interpret_row}
HALF = dict(input_per_million="0.5")


def frame(n, rows=None, *, source=V1, overlap=False, **changes):
    """Snapshot ``n`` of the stream, completed ``n`` days after T0, as the accepted parser reads it.
    ``rows`` maps an offering id to the raw fields that differ from a plain text model priced 1 and 2;
    without ``rows`` the snapshot holds the one offering "A" with ``changes``. ``overlap`` starts the
    snapshot before the previous day's completion."""
    at = T0 + n * DAY
    rows = {"A": changes} if rows is None else rows
    made = []
    for name, spec in rows.items():
        row = dict(id=name, model_type="text", input_per_million="1", output_per_million="2", discount_percent="0")
        if source is V2:
            row.update(endpoint="/v1/chat/completions", supported_endpoints=[])
        row.update(spec)
        made.append(row)
    parsed = legacy.parse_catalog(json.dumps({"models": made}), observed_at=at, source=source)
    assert parsed.accepted, parsed.diagnostics
    records = tuple(ObservationRecord(n, o.offering_id, o.observed_at, None, None, o.unsupported_pricing,
                                      o.raw_offering, o.advertised_quote) for o in parsed.observations)
    started = at - (30 * HOUR if overlap else timedelta(0))
    return SnapshotFrame(SnapshotRecord(n, STREAM, started, at, source), records)


def one(**changes):
    """The policy's result for a one-row v1 snapshot whose raw row has ``changes``."""
    made = frame(1, **changes)
    return policy.interpret_row(made.snapshot, made.observations[0])


def altered(**replaced):
    """The policy's result for the plain row with fields of the stored record replaced."""
    made = frame(1)
    return policy.interpret_row(made.snapshot, dataclasses.replace(made.observations[0], **replaced))


def requoted(**basis):
    made = frame(1)
    quote = made.observations[0].advertised_quote
    return dataclasses.replace(quote, basis=dataclasses.replace(quote.basis, **basis))


def reduce(*frames):
    return reduce_history(POLICY_MANIFEST, CODE, STREAM, tuple(frames))


def evaluate(*frames, now=None):
    """The frames interpreted with the two Cheaper Inference policies and no projection."""
    now = max(f.snapshot.completed_at for f in frames) if now is None else now
    return interpret_with(POLICY_MANIFEST, CODE, {STREAM: tuple(frames)}, now=now)


def amounts(state):
    (group,) = state.price_groups
    return {component.dimension: component.amount for component in group.components}


def state_of(result):
    (emitted,) = result.emitted
    return emitted.state


def runs(offer):
    return [(o.first_snapshot_id, o.last_snapshot_id, o.close_reason, o.presence_episode) for o in offer.occurrences]


# ---------------------------------------------------------------------------
# The policy: one row (G.2; AM-13; PR-7, PR-9, PR-10)

def value_text(state, value='["n"]'):
    return ('["r","Value",[["state",["e","%s"]],["value",%s],["raw",["n"]],["pointer",["n"]],["field_class",["n"]],'
            '["reason",["n"]]]]' % (state, value))


def component_text(dimension, amount):
    unit = value_text("KNOWN", '["r","BillingUnit",[["kind",["s","token"]],["quantity",["d","1e6"]]]]')
    return ('["a",[["r","Dimension",[["kind",["e","%s"]],["other",["n"]]]],["e","LIST"],%s,%s,%s]]'
            % (dimension, value_text("KNOWN", '["d","%s"]' % amount), value_text("KNOWN", '["s","USD"]'), unit))


def condition_text(name, value):
    return '["a",[["s","%s"],%s]]' % (name, value_text("KNOWN", '["s",%s]' % json.dumps(value)))


APPLICABILITY_TEXT = '["r","Applicability",[' + ",".join(
    '["%s",%s]' % (name, value_text("NOT_REPRESENTED")) for name in (
        "execution_mode", "service_tier", "pricing_variant", "context_band", "region", "data_retention")) + (
    ',["time_restriction",["r","TimeRestriction",[["kind",["e","NO_DECLARED_RESTRICTION"]],["start",["n"]],'
    '["end",["n"]],["raw_text",["n"]],["pointer",["n"]],["reason",["n"]]]]]]]')
PLAIN_KEY = 'ci-basis-v1:["o",[["model_type",["s","text"]]]]'
PLAIN_CONTENT = (
    '["a",[["a",[["a",[' + APPLICABILITY_TEXT + ',["a",[' + component_text("INPUT_TOKENS", "1e0") + ","
    + component_text("OUTPUT_TOKENS", "2e0") + ']]]]]],["a",[' + condition_text("conditions_key", PLAIN_KEY) + ","
    + condition_text("price_kind", "provider_advertised_catalog") + "," + condition_text("tier", "base")
    + ']],["a",[]],["a",[]],["a",[]],["a",[["a",[["s","$.discount_percent"],["e","TERMS_POSSIBLE"],["s","0"]]]]]]]')
A_ID = "mpwo1:3e7010e2dc118f5577142d1daec2f973688633ac64166d864a86b854d7909ccb"
PLAIN_DIGEST = "bc1755d067d615cc84fcf6058065f891f38a4adcc49e38626d2c9fbf3f512217"


class PolicyDeclarationTests(unittest.TestCase):
    def test_policy_ref_is_the_manifests(self):
        (binding,) = [b for b in POLICY_MANIFEST.bindings if b.binding_id == "ci.public.v1"]
        self.assertEqual(policy.POLICY, binding.policy)
        self.assertEqual(policy.POLICY, PolicyRef("mpw-offers-ci-v1", 1))
        declaration = declaration_for(POLICY_MANIFEST, policy.POLICY)
        self.assertIs(declaration.posture, PolicyPosture.INTERPRETING)
        self.assertEqual((declaration.discriminator_kinds, declaration.emissions), ((), ()))

    def test_static_declarations(self):
        self.assertEqual((policy.SELLER_ID, policy.CHANNEL_ID), ("cheaper_inference", "cheaper_inference.api"))
        self.assertEqual(policy.SOURCE_POLICY, "ci-advertised-base-token-v1")
        self.assertEqual(policy.PRIMARY_SCOPE, (DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS))
        self.assertIsNone(policy.BILLING_SCOPE_ROOT)
        self.assertIs(policy.BILLING_SCOPE_COMPLETE, False)                        # AM-3 §2
        self.assertEqual(policy.PARTIAL_RATE_SCOPE_CODE, "ci_v1_advertised_base_token_rates")   # AM-6 §1
        self.assertEqual(policy.CHARGE_POSSIBLE_FIELD_PATHS, ())                   # AM-9 §3
        self.assertEqual(policy.APPLICABILITY_REQUIREMENTS, ("execution_mode", "service_tier"))
        self.assertEqual(policy.SUPPORTED_SCENARIOS, ())
        self.assertLessEqual(set(policy.APPLICABILITY_REQUIREMENTS),
                             {field.name for field in dataclasses.fields(Applicability)})
        self.assertEqual((policy.QUOTE_UNSUPPORTED, policy.QUOTE_COMPONENT_UNKNOWN),
                         ("ci_v1_quote_unsupported", "quote_component_unknown"))

    def test_uninterpreted_fields_are_the_prices_outside_the_conditions_key(self):   # C20
        self.assertEqual(set(policy.UNINTERPRETED_FIELDS),
                         legacy._EXCLUDED - {"id", "input_per_million", "output_per_million", "logo_url", "aliases"})
        self.assertEqual(list(policy.UNINTERPRETED_FIELDS), sorted(policy.UNINTERPRETED_FIELDS))
        self.assertEqual(len(policy.UNINTERPRETED_FIELDS), 11)
        self.assertLessEqual(set(policy.UNINTERPRETED_FIELDS), legacy._KNOWN)

    def test_the_expected_basis_is_the_one_the_accepted_parser_writes(self):
        basis = frame(1).observations[0].advertised_quote.basis
        self.assertEqual({name: getattr(basis, name) for name in vars(basis) if name != "conditions_key"},
                         {"stream_id": "cheaper_inference.public.standard",
                          "price_kind": "provider_advertised_catalog", "currency": "USD",
                          "unit": "per_million_tokens", "billing_dimension": "text_token", "tier": "base",
                          "interpretation_policy": "ci-advertised-base-token-v1"})


class PolicyRowTests(unittest.TestCase):
    def test_a_quoted_row_is_one_offer_with_two_list_rates(self):
        result = one()
        self.assertEqual((result.outcome, result.reason, result.policy), (OO.INTERPRETED, None, policy.POLICY))
        (emitted,) = result.emitted
        self.assertEqual(emitted.key, OfferKey(IDENTITY_SCHEME, "cheaper_inference", "cheaper_inference.api", "A",
                                               None))
        self.assertEqual(emitted.key, policy.offer_key("A"))
        self.assertEqual(emitted.state.offer_id, offer_id(emitted.key))
        self.assertEqual(emitted.display_name, missing())
        state = emitted.state
        (group,) = state.price_groups
        self.assertEqual(group.applicability, Applicability.unrepresented())
        self.assertEqual([c.dimension for c in group.components], [IN, OUT])
        for component in group.components:
            self.assertIs(component.commercial_role, CommercialRole.LIST)
            self.assertEqual(component.currency, known("USD"))
            self.assertEqual(component.unit, known(BillingUnit("token", 1000000)))
        self.assertEqual(amounts(state), {IN: known(Decimal("1")), OUT: known(Decimal("2"))})
        self.assertEqual((state.eligibility, state.usage_limits, state.program_references), ((), (), ()))

    def test_identity_is_the_exact_offering_id(self):
        made = frame(1, {"vendor/Model:free": {}, "vendor/model:free": {}, "vendor/model": {}})
        results = [policy.interpret_row(made.snapshot, row) for row in made.observations]
        keys = [r.emitted[0].key.exact_provider_catalog_id for r in results]
        self.assertEqual(sorted(keys), ["vendor/Model:free", "vendor/model", "vendor/model:free"])
        self.assertEqual(len({r.emitted[0].state.offer_id for r in results}), 3)

    def test_quote_basis_becomes_conditions(self):
        state = state_of(one())
        key = frame(1).observations[0].advertised_quote.basis.conditions_key
        self.assertEqual(state.conditions, (Condition("conditions_key", known(key)),
                                            Condition("price_kind", known("provider_advertised_catalog")),
                                            Condition("tier", known("base"))))
        self.assertEqual(key, PLAIN_KEY)

    def test_a_conditions_key_change_is_new_content(self):
        base = state_of(one()).content_digest
        for changes in (dict(context_length=1000), dict(supports_vision=True), dict(provider_name="Vendor"),
                        dict(input_token_price_threshold=1000, input_per_million_above_threshold="3"),
                        dict(is_free=True), dict(media_prices={})):
            self.assertNotEqual(state_of(one(**changes)).content_digest, base, changes)
        for changes in (dict(logo_url="https://x.example/a.png"), dict(aliases=["a"]), dict(logo_url=None)):
            self.assertEqual(state_of(one(**changes)).content_digest, base, changes)     # not commercial content

    def test_an_unknown_component_is_unknown_not_missing(self):
        both = one(input_per_million="x", output_per_million="-1")
        self.assertEqual(both.outcome, OO.PARTIAL)
        self.assertEqual(amounts(state_of(both)), {IN: unknown("quote_component_unknown"),
                                                   OUT: unknown("quote_component_unknown")})
        half = one(output_per_million="NaN")
        self.assertEqual((half.outcome, half.reason), (OO.PARTIAL, None))
        self.assertEqual(amounts(state_of(half)), {IN: known(Decimal("1")), OUT: unknown("quote_component_unknown")})

    def test_zero_rates_are_known_zeros(self):                                     # the FREE assessment is U6
        result = one(input_per_million="0.000", output_per_million="0")
        self.assertEqual(result.outcome, OO.INTERPRETED)
        self.assertEqual(amounts(state_of(result)), {IN: known(Decimal("0")), OUT: known(Decimal("0"))})

    def test_a_row_without_a_quote_is_evidence_only(self):
        for changes in (dict(model_type="image"), dict(zero_data_retention=True), dict(unknown_field=1),
                        dict(media_unit_price="1"), dict(media_prices={"a": "1"}), dict(image_pricing_unit="image"),
                        dict(input_token_price_threshold=0), dict(input_per_million_above_threshold="3")):
            result = one(**changes)
            self.assertEqual((result.outcome, result.reason, result.emitted, result.policy),
                             (OO.EVIDENCE_ONLY, "ci_v1_quote_unsupported", (), policy.POLICY), changes)

    def test_pr7_discount_and_reference_fields_stay_uninterpreted(self):
        result = one(discount_percent="45.00", reference_input_per_million="3.000000",
                     reference_output_per_million=None, cache_read_per_million="0.25",
                     reference_media_prices={"image": "1"}, cache_write_per_million=None)
        self.assertEqual(result.outcome, OO.INTERPRETED)
        state = state_of(result)
        self.assertEqual([(f.field_path, f.field_class, f.tagged_value.tree) for f in state.uninterpreted], [
            ("$.cache_read_per_million", FieldClass.TERMS_POSSIBLE, ("s", "0.25")),
            ("$.cache_write_per_million", FieldClass.TERMS_POSSIBLE, ("n",)),
            ("$.discount_percent", FieldClass.TERMS_POSSIBLE, ("s", "45.00")),
            ("$.reference_input_per_million", FieldClass.TERMS_POSSIBLE, ("s", "3.000000")),
            ("$.reference_media_prices", FieldClass.TERMS_POSSIBLE, ("o", (("image", ("s", "1")),))),
            ("$.reference_output_per_million", FieldClass.TERMS_POSSIBLE, ("n",))])
        self.assertEqual(state.program_references, ())                               # no DISCOUNT, no promotion
        self.assertEqual(amounts(state), {IN: known(Decimal("1")), OUT: known(Decimal("2"))})   # rates not reduced
        plain = state_of(one())
        self.assertEqual([f.field_path for f in plain.uninterpreted], ["$.discount_percent"])
        self.assertNotEqual(state.content_digest, plain.content_digest)
        self.assertNotEqual(state_of(one(discount_percent="10")).content_digest, plain.content_digest)
        self.assertNotEqual(state_of(one(cache_read_per_million=None)).content_digest, plain.content_digest)

    def test_every_listed_field_is_kept_and_none_is_charge_possible(self):
        values = {name: None for name in policy.UNINTERPRETED_FIELDS}
        values.update(discount_percent="5", reference_media_prices={})
        state = state_of(one(**values))
        self.assertEqual([f.field_path for f in state.uninterpreted],
                         ["$." + name for name in policy.UNINTERPRETED_FIELDS])
        self.assertEqual({f.field_class for f in state.uninterpreted}, {FieldClass.TERMS_POSSIBLE})

    def test_pr9_pr10_available_until(self):                                       # AM-13
        cases = [({}, TimeRestriction.none()),
                 (dict(available_until=None),
                  TimeRestriction.unresolved("$.available_until", "available_until_null_semantics_unestablished")),
                 (dict(available_until="2027-01-01T00:00:00Z"),
                  TimeRestriction.unresolved("$.available_until", "available_until_uninterpreted")),
                 (dict(available_until=""),
                  TimeRestriction.unresolved("$.available_until", "available_until_uninterpreted"))]
        digests = []
        for changes, expected in cases:
            result = one(**changes)
            state = state_of(result)
            (group,) = state.price_groups
            self.assertEqual(group.applicability.time_restriction, expected, changes)
            self.assertEqual(dataclasses.replace(group.applicability, time_restriction=TimeRestriction.none()),
                             Applicability.unrepresented())
            self.assertEqual(result.outcome, OO.INTERPRETED)                         # the rates are kept
            self.assertEqual(amounts(state), {IN: known(Decimal("1")), OUT: known(Decimal("2"))})
            digests.append(state.content_digest)
        self.assertEqual(len(set(digests)), 4)                                       # absent and null stay distinct

    def test_evidence_and_provenance(self):
        made = frame(3)
        row = dataclasses.replace(made.observations[0], observed_at=T0 + 3 * DAY - HOUR)
        result = policy.interpret_row(dataclasses.replace(made.snapshot, started_at=T0), row)

        def ref(path):
            return EvidenceRef(EvidenceKind.FEED_OBSERVATION, 3, "A", "cheaper_inference.public.standard",
                               "https://api.cheaperinference.com/public/models",
                               "cheaper-inference-public-models-v1", path, T0 + 3 * DAY - HOUR)
        self.assertEqual(result.evidence, ref("$"))
        (group,) = state_of(result).price_groups
        origin = Origin(OriginKind.SOURCE_DECLARED, None)
        self.assertEqual([c.provenance for c in group.components], [
            ProvenanceRecord((ref("$.input_per_million"),), origin, policy.POLICY, "ci-advertised-base-token-v1",
                             "ci.v1.input", ()),
            ProvenanceRecord((ref("$.output_per_million"),), origin, policy.POLICY, "ci-advertised-base-token-v1",
                             "ci.v1.output", ())])
        for other in (one(model_type="image"), altered(input_per_million=Decimal("1"))):
            self.assertEqual(other.evidence, dataclasses.replace(ref("$"), snapshot_id=1, observed_at=T0 + DAY))

    def test_golden_identity_and_content(self):
        state = state_of(one())
        self.assertEqual(state.offer_id, A_ID)
        text = encode_tagged(content_tree(
            price_groups=state.price_groups, conditions=state.conditions, eligibility=state.eligibility,
            usage_limits=state.usage_limits, program_references=state.program_references,
            uninterpreted=state.uninterpreted))
        self.assertEqual(text, PLAIN_CONTENT)
        self.assertEqual(state.content_digest, PLAIN_DIGEST)
        self.assertEqual(state.content_digest, digest("mpw-content-v1", _as_tree(json.loads(PLAIN_CONTENT))))

    def test_rows_outside_the_contract_are_inconsistent(self):
        def inconsistent(result, reason):
            self.assertEqual((result.outcome, result.reason, result.emitted, result.policy),
                             (OO.ROW_INCONSISTENT, reason, (), policy.POLICY))
        inconsistent(altered(input_per_million=Decimal("1")), "ci_v1_unexpected_price_column")
        inconsistent(altered(output_per_million=Decimal("0")), "ci_v1_unexpected_price_column")
        inconsistent(altered(input_per_million=Decimal("1"), advertised_quote=None), "ci_v1_unexpected_price_column")
        for name in ("stream_id", "price_kind", "currency", "unit", "billing_dimension", "tier",
                     "interpretation_policy"):
            inconsistent(altered(advertised_quote=requoted(**{name: "other"})), "ci_v1_quote_basis_unexpected")
            inconsistent(altered(advertised_quote=requoted(**{name: None})), "ci_v1_quote_basis_unexpected")
        inconsistent(altered(advertised_quote=requoted(conditions_key=5)), "ci_v1_quote_basis_unexpected")

        class Text(str):
            pass
        for name, value in (("tier", "base"), ("currency", "USD"), ("stream_id", STREAM)):     # exact str only
            inconsistent(altered(advertised_quote=requoted(**{name: Text(value)})), "ci_v1_quote_basis_unexpected")
        inconsistent(altered(advertised_quote=requoted(tier="base", currency="usd")), "ci_v1_quote_basis_unexpected")
        quote = frame(1).observations[0].advertised_quote
        for bad in (Decimal("-1"), Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), 1, "1", True):
            for side in ("input_usd_per_million", "output_usd_per_million"):
                inconsistent(altered(advertised_quote=dataclasses.replace(quote, **{side: bad})),
                             "ci_v1_quote_amount_invalid")
        inconsistent(altered(input_per_million=Decimal("1"), advertised_quote=requoted(tier="x")),
                     "ci_v1_unexpected_price_column")                                # the first that applies
        inconsistent(altered(advertised_quote=dataclasses.replace(requoted(tier="x"),
                                                                 input_usd_per_million=Decimal("-1"))),
                     "ci_v1_quote_basis_unexpected")
        self.assertEqual(altered(advertised_quote=requoted(conditions_key="other")).outcome, OO.INTERPRETED)
        self.assertIsNone(policy.inconsistency(frame(1).snapshot, frame(1).observations[0]))

    def test_unexpected_errors_propagate(self):
        with self.assertRaises((AttributeError, TypeError)): altered(advertised_quote="1.00")
        with self.assertRaises((AttributeError, TypeError)): altered(source_record=None)
        made = frame(1)
        bare = dataclasses.replace(made.snapshot, source=SourceMetadata(legacy.SOURCE_URL, {}))
        with self.assertRaises(KeyError): policy.interpret_row(bare, made.observations[0])

    def test_inputs_are_not_mutated_and_results_are_detached(self):
        made = frame(1, reference_media_prices={"image": "1"})
        row = made.observations[0]
        before = (json.dumps(row.source_record, sort_keys=True), json.dumps(row.conditions, sort_keys=True))
        result = policy.interpret_row(made.snapshot, row)
        expected = state_of(result).content_digest
        self.assertEqual((json.dumps(row.source_record, sort_keys=True), json.dumps(row.conditions, sort_keys=True)),
                         before)
        row.source_record["reference_media_prices"]["image"] = "2"
        self.assertEqual(state_of(result).uninterpreted[1].tagged_value.tree, ("o", (("image", ("s", "1")),)))
        self.assertEqual(state_of(result).content_digest, expected)

    def test_the_result_depends_on_the_snapshot_only_through_its_source(self):       # R14
        first = frame(1, {"A": {}, "B": {"model_type": "image"}, "C": {"output_per_million": "x"}})
        later = frame(9, {"A": {}, "B": {"model_type": "image"}, "C": {"output_per_million": "x"}, "D": {}})
        for a, b in zip(first.observations, later.observations):
            x, y = policy.interpret_row(first.snapshot, a), policy.interpret_row(later.snapshot, b)
            self.assertEqual((x.outcome, x.reason, [(e.key, e.state.content_digest, e.display_name) for e in x.emitted]),
                             (y.outcome, y.reason, [(e.key, e.state.content_digest, e.display_name) for e in y.emitted]))

    def test_ambient_decimal_context_does_not_matter(self):
        made = frame(1, {"A": {"input_per_million": "1.2345678901234567890123456789"}, "B": {}})
        expected = [policy.interpret_row(made.snapshot, row) for row in made.observations]
        with localcontext() as context:
            context.prec = 2
            self.assertEqual([policy.interpret_row(made.snapshot, row) for row in made.observations], expected)


def _as_tree(value):
    """A tagged tree read back from its JSON text: lists become tuples."""
    return tuple(_as_tree(item) for item in value) if type(value) is list else value


# ---------------------------------------------------------------------------
# The policy through the reducer (D.5; AM-12 §5; PR-3, PR-4, PR-5)

class HistoryTests(unittest.TestCase):
    def test_a_price_or_basis_change_closes_the_occurrence(self):
        (offer,) = reduce(frame(1), frame(2), frame(3, input_per_million="0.5"),
                          frame(4, input_per_million="0.5", context_length=1000),
                          frame(5, input_per_million="0.5", context_length=1000, discount_percent="10"),
                          frame(6), frame(7, logo_url="https://x.example/a.png")).offers
        self.assertEqual(runs(offer), [(1, 2, CR.CONTENT_CHANGED, 0), (3, 3, CR.CONTENT_CHANGED, 0),
                                       (4, 4, CR.CONTENT_CHANGED, 0), (5, 5, CR.CONTENT_CHANGED, 0),
                                       (6, 7, CR.OPEN, 0)])
        self.assertEqual(offer.occurrences[0].content_digest, offer.occurrences[4].content_digest)
        self.assertIs(offer.presence, P.PRESENT)

    def test_states_that_differ_only_in_number_spelling_are_one_occurrence(self):
        (offer,) = reduce(frame(1, input_per_million="1.250000", output_per_million="10"),
                          frame(2, input_per_million="1.25", output_per_million="1e1"),
                          frame(3, input_per_million="1.25", output_per_million="10.0", discount_percent="0.0")).offers
        self.assertEqual(runs(offer), [(1, 2, CR.CONTENT_CHANGED, 0), (3, 3, CR.OPEN, 0)])   # a retained string differs

    def test_pr3_a_row_without_a_quote_is_a_barrier(self):                       # AM-12 §5
        result = reduce(frame(1), frame(2, model_type="image"), frame(3, model_type="image"), frame(4))
        (offer,) = result.offers
        self.assertEqual(runs(offer), [(1, 1, CR.UNINTERPRETABLE, 0), (4, 4, CR.OPEN, 1)])
        self.assertEqual([s.outcome for s in result.snapshots], [SO.INTERPRETED] * 4)
        self.assertEqual([o.outcome for s in result.snapshots for o in s.observations],
                         [OO.INTERPRETED, OO.EVIDENCE_ONLY, OO.EVIDENCE_ONLY, OO.INTERPRETED])
        (ended,) = reduce(frame(1), frame(2, model_type="image")).offers
        self.assertEqual((runs(ended), ended.presence), ([(1, 1, CR.UNINTERPRETABLE, 0)], P.LATEST_EVIDENCE_ONLY))
        self.assertEqual(reduce(frame(1, model_type="image"), frame(2, model_type="image")).offers, ())

    def test_pr3_pr5_a_v2_snapshot_is_a_barrier(self):
        result = reduce(frame(1), frame(2, source=V2), frame(3, source=V2), frame(4), frame(5, source=V2))
        (offer,) = result.offers
        self.assertEqual(runs(offer), [(1, 1, CR.UNINTERPRETABLE, 0), (4, 4, CR.UNINTERPRETABLE, 1)])
        self.assertIs(offer.presence, P.LATEST_EVIDENCE_ONLY)                        # PR-5
        self.assertEqual([(s.outcome, s.policy) for s in result.snapshots],
                         [(SO.INTERPRETED, policy.POLICY), (SO.EVIDENCE_ONLY, ci_v2.POLICY),
                          (SO.EVIDENCE_ONLY, ci_v2.POLICY), (SO.INTERPRETED, policy.POLICY),
                          (SO.EVIDENCE_ONLY, ci_v2.POLICY)])
        evaluation = evaluate(frame(1), frame(2, source=V2)).evaluations[0]
        self.assertEqual((evaluation.status.current, evaluation.status.primary_reason, evaluation.freshness),
                         (False, NotCurrentReason.LATEST_EVIDENCE_ONLY, None))

    def test_absence_an_empty_snapshot_and_an_overlap(self):
        result = reduce(frame(1), frame(2, {}), frame(3), frame(4, {"B": {}}), frame(5), frame(6, overlap=True))
        offers = {offer.offer_key.exact_provider_catalog_id: offer for offer in result.offers}
        self.assertEqual(runs(offers["A"]), [(1, 1, CR.ABSENT, 0), (3, 3, CR.ABSENT, 1),
                                             (5, 5, CR.TIME_ORDER_RESET, 2), (6, 6, CR.OPEN, 2)])
        self.assertEqual((runs(offers["B"]), offers["B"].presence), ([(4, 4, CR.ABSENT, 0)], P.ABSENT_FROM_LATEST))

    def test_an_unknown_component_is_a_state_of_its_own(self):
        (offer,) = reduce(frame(1), frame(2, input_per_million="x"), frame(3, input_per_million="x"), frame(4)).offers
        self.assertEqual(runs(offer), [(1, 1, CR.CONTENT_CHANGED, 0), (2, 3, CR.CONTENT_CHANGED, 0),
                                       (4, 4, CR.OPEN, 0)])

    def test_pr4_a_fresh_latest_v1_offer_can_be_current(self):
        made = evaluate(frame(1), frame(2), now=T0 + 2 * DAY + HOUR)
        (evaluation,) = made.evaluations
        self.assertEqual((evaluation.status.current, evaluation.freshness.category.name,
                          evaluation.freshness.basis_kind.name, evaluation.freshness.basis_time,
                          evaluation.freshness.state.name, evaluation.group_states),
                         (True, "LIVE_FEED", "OBSERVED", known(T0 + 2 * DAY), "FRESH",
                          (ApplicabilityState.NO_DECLARED_RESTRICTION,)))
        (stale,) = evaluate(frame(1), frame(2), now=T0 + 4 * DAY).evaluations
        self.assertEqual((stale.status.current, stale.status.primary_reason), (False, NotCurrentReason.STALE))

    def test_pr9_an_unresolved_available_until_is_not_current(self):               # AM-13, disclosed consequence
        for value in (None, "2027-01-01T00:00:00Z"):
            made = evaluate(frame(1, available_until=value), now=T0 + DAY)
            (evaluation,) = made.evaluations
            self.assertEqual((evaluation.status.current, evaluation.status.all_reasons, evaluation.group_states,
                              evaluation.freshness.state.name),
                             (False, (NotCurrentReason.RESTRICTION_UNRESOLVED,),
                              (ApplicabilityState.RESTRICTION_UNRESOLVED,), "FRESH"))
            (offer,) = made.offers
            self.assertEqual((offer.presence, len(offer.occurrences)), (P.PRESENT, 1))     # the occurrence is kept

    def test_an_unchanged_row_is_not_interpreted_again(self):
        calls = []

        def counting(snapshot, row):
            calls.append((snapshot.id, row.offering_id))
            return policy.interpret_row(snapshot, row)
        frames = (frame(1, {"A": {}, "B": {}}), frame(2, {"A": {}, "B": {"input_per_million": "3"}}),
                  frame(3, {"A": {}, "B": {"input_per_million": "3"}}))
        result = reduce_history(POLICY_MANIFEST, {policy.POLICY: counting}, STREAM, frames)
        self.assertEqual(calls, [(1, "A"), (1, "B"), (2, "B")])
        self.assertEqual([len(o.occurrences) for o in result.offers], [1, 2])
        self.assertEqual(result, reduce(*frames))


# ---------------------------------------------------------------------------
# The legacy event projection (AM-12; PR-2, PR-11 to PR-15)

def project(*frames):
    return changes_ci_v1.project(tuple(frames), reduce(*frames))


def lives(changes):
    return [(c.from_snapshot_id, c.to_snapshot_id, c.legacy.active_through_snapshot_id, c.legacy.cleared_by)
            for c in changes]


def history(rng, length):
    """A random valid stream history: v1 and v2 snapshots, empty snapshots, absent rows, rows without a
    quote, unknown components, basis changes, uninterpreted-field changes and overlapping snapshots."""
    frames = []
    for n in range(1, length + 1):
        rows = {}
        for name in "ABC":
            if rng.random() < 0.08:
                continue
            spec = dict(input_per_million=rng.choice(["1", "1", "0.5", "0.5", "0.25", "0", "2", "x"]),
                        output_per_million=rng.choice(["2", "2", "2", "1", "0", "x"]))
            roll = rng.random()
            if roll < 0.08:
                spec["discount_percent"] = rng.choice(["10", "20"])
            elif roll < 0.14:
                spec["context_length"] = rng.choice([1000, 2000])
            elif roll < 0.18:
                spec["model_type"] = "image"
            elif roll < 0.24:
                spec["available_until"] = rng.choice([None, "2027-01-01"])
            rows[name] = spec
        if rng.random() < 0.05:
            rows = {}
        frames.append(frame(n, rows, source=V2 if rng.random() < 0.08 else V1, overlap=rng.random() < 0.06))
    return tuple(frames)


L = LegacyClearReason


class LegacyProjectionTests(unittest.TestCase):
    def test_pr11_one_change_per_decrease_and_its_life_advances(self):
        first = (frame(1), frame(2, **HALF))
        (made,) = project(*first)
        offer = reduce(*first).offers[0]
        self.assertEqual(made, ObservedPriceChange(
            offer.offer_id, 0, 1, 1, 2, T0 + 2 * DAY,
            (DimensionChange(IN, Decimal("1"), Decimal("0.5"), ChangeDirection.DECREASE, Decimal("50"),
                             PercentageStatus.EXACT),
             DimensionChange(OUT, Decimal("2"), Decimal("2"), ChangeDirection.UNCHANGED, Decimal("0"),
                             PercentageStatus.EXACT)),
            ChangeAggregate.DECREASE, False, LegacyEvent(2, None), 0, 0))
        longer = first + (frame(3, **HALF), frame(4, **HALF))
        self.assertEqual(project(*longer), (dataclasses.replace(made, legacy=LegacyEvent(4, None)),))
        self.assertEqual(changes_ci_v1.current_events(project(*longer)), project(*longer))     # AM-12 §4
        self.assertEqual(project(frame(1)), ())
        self.assertEqual(project(), ())
        self.assertEqual(project(frame(1), frame(2), frame(3, input_per_million="3")), ())
        self.assertEqual(project(frame(1, input_per_million="1.250000"), frame(2, input_per_million="1.25"),
                                 frame(3, input_per_million="1.25", discount_percent="0.0")), ())

    def test_pr12_what_clears_an_event(self):
        base = (frame(1), frame(2, **HALF))
        cases = [(frame(3, input_per_million="0.75"), L.INCREASE),
                 (frame(3, input_per_million="0.25", output_per_million="3"), L.MIXED),
                 (frame(3, {}), L.ABSENCE), (frame(3, {"B": {}}), L.ABSENCE),
                 (frame(3, context_length=1000, **HALF), L.BASIS_CHANGED),
                 (frame(3, model_type="image", **HALF), L.QUOTE_UNSUPPORTED),
                 (frame(3, source=V2, **HALF), L.QUOTE_UNSUPPORTED),
                 (frame(3, overlap=True, **HALF), L.TIME_ORDER_RESET),
                 (frame(3, input_per_million="x"), L.UNKNOWN_COMPONENT),
                 (frame(3, input_per_million="x", output_per_million="x"), L.UNKNOWN_COMPONENT)]
        for third, reason in cases:
            with self.subTest(reason=reason, source=third.snapshot.source.metadata["source_contract"]):
                (made,) = project(*base, third)
                self.assertEqual(lives((made,)), [(1, 2, 2, reason)])
                self.assertEqual(changes_ci_v1.current_events((made,)), ())
                (still,) = project(*base, third, frame(4), frame(5))
                self.assertEqual(lives((still,)), [(1, 2, 2, reason)])               # it stays cleared

    def test_a_second_decrease_replaces_the_first(self):
        made = project(frame(1), frame(2, **HALF), frame(3, **HALF), frame(4, input_per_million="0.25"),
                       frame(5, input_per_million="0.25", output_per_million="1"))
        self.assertEqual(lives(made), [(1, 2, 3, L.DECREASE), (3, 4, 4, L.DECREASE), (4, 5, 5, None)])
        self.assertEqual([(c.from_occurrence, c.to_occurrence) for c in made], [(0, 1), (1, 2), (2, 3)])
        self.assertEqual([c.dimension_changes[1].direction for c in made],
                         [ChangeDirection.UNCHANGED, ChangeDirection.UNCHANGED, ChangeDirection.DECREASE])
        self.assertEqual(changes_ci_v1.current_events(made), made[2:])

    def test_an_event_outlives_an_occurrence_that_changes_only_its_context(self):   # Astra's second look, question 5
        frames = (frame(1), frame(2, **HALF), frame(3, discount_percent="10", **HALF),
                  frame(4, discount_percent="10", input_per_million="0.25"))
        (offer,) = reduce(*frames).offers
        self.assertEqual(runs(offer), [(1, 1, CR.CONTENT_CHANGED, 0), (2, 2, CR.CONTENT_CHANGED, 0),
                                       (3, 3, CR.CONTENT_CHANGED, 0), (4, 4, CR.OPEN, 0)])
        made = project(*frames)
        self.assertEqual(lives(made), [(1, 2, 3, L.DECREASE), (3, 4, 4, None)])     # still carried through snapshot 3
        self.assertEqual([(c.from_occurrence, c.to_occurrence, c.context_changed) for c in made],
                         [(0, 1, False), (2, 3, False)])
        self.assertEqual(lives(project(*frames[:3])), [(1, 2, 3, None)])             # no change joins 2 to 3

    def test_a_return_after_a_barrier_starts_a_fresh_baseline(self):
        made = project(frame(1), frame(2, **HALF), frame(3, source=V2, **HALF), frame(4, **HALF),
                       frame(5, input_per_million="0.25"), frame(6, {}), frame(7, input_per_million="0.1"),
                       frame(8, input_per_million="0.05"))
        self.assertEqual(lives(made), [(1, 2, 2, L.QUOTE_UNSUPPORTED), (4, 5, 5, L.ABSENCE), (7, 8, 8, None)])
        self.assertEqual([(c.from_occurrence, c.to_occurrence) for c in made], [(0, 1), (2, 3), (4, 5)])

    def test_each_offering_has_its_own_events(self):
        frames = (frame(1, {"Y": {}, "X": {}, "Z": {}}),
                  frame(2, {"Y": HALF, "X": {}, "Z": {"output_per_million": "1"}}),
                  frame(3, {"Y": HALF, "X": HALF}))
        made = project(*frames)
        ids = {name: offer_id(policy.offer_key(name)) for name in "XYZ"}
        self.assertGreater(ids["X"], ids["Y"])                                        # not the order of the names
        self.assertGreater(ids["Y"], ids["Z"])
        self.assertEqual([(c.offer_id, c.to_snapshot_id, c.legacy.active_through_snapshot_id, c.legacy.cleared_by)
                          for c in made],
                         [(ids["Z"], 2, 2, L.ABSENCE), (ids["Y"], 2, 3, None), (ids["X"], 3, 3, None)])
        self.assertEqual([item[0] for item in changes_ci_v1.legacy_events(frames)], ["X", "Y", "Z"])
        self.assertEqual(changes_ci_v1.current_events(made), made[1:])
        self.assertEqual(changes_ci_v1.current_events((dataclasses.replace(made[1], legacy=None), made[2])),
                         made[2:])                                                    # not a legacy event at all

    def test_context_changed_is_about_everything_but_the_amounts(self):
        plain = project(frame(1), frame(2, **HALF))
        self.assertEqual([c.context_changed for c in plain], [False])
        for changes in (dict(discount_percent="50"), dict(cache_read_per_million="0.1"),
                        dict(reference_input_per_million="1")):
            (made,) = project(frame(1), frame(2, **dict(HALF, **changes)))
            self.assertIs(made.context_changed, True, changes)
            self.assertEqual(dataclasses.replace(made, context_changed=False), plain[0])
        (same,) = project(frame(1, discount_percent="50"), frame(2, discount_percent="50", **HALF))
        self.assertIs(same.context_changed, False)
        (logo,) = project(frame(1), frame(2, logo_url="https://x.example/a.png", **HALF))
        self.assertIs(logo.context_changed, False)

    def test_a_zero_base_and_a_rounded_percentage_are_carried_as_the_legacy_code_gives_them(self):
        (made,) = project(frame(1, output_per_million="0"), frame(2, output_per_million="0", **HALF))
        self.assertEqual(made.dimension_changes[1], DimensionChange(
            OUT, Decimal("0"), Decimal("0"), ChangeDirection.UNCHANGED, None, PercentageStatus.ZERO_BASE))
        (third,) = project(frame(1, input_per_million="3"), frame(2, input_per_million="2"))
        expected = advertised_detection.analyze_advertised_history(
            (frame(1, input_per_million="3"), frame(2, input_per_million="2")), now=T0 + 2 * DAY
        ).offerings[0].decrease_event.input
        self.assertIs(third.dimension_changes[0].percentage_status, PercentageStatus.ROUNDED)
        self.assertEqual(third.dimension_changes[0].percentage, expected.percentage)
        (to_zero,) = project(frame(1), frame(2, input_per_million="0"))
        self.assertEqual((to_zero.dimension_changes[0].current, to_zero.dimension_changes[0].percentage),
                         (Decimal("0"), Decimal("100")))

    def test_ambient_decimal_context_does_not_matter(self):
        frames = (frame(1), frame(2, input_per_million="0.3333333333"))
        expected = project(*frames)
        self.assertEqual(len(expected), 1)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(project(*frames), expected)

    def test_pr13_every_frame_reaches_the_legacy_analysis_unfiltered(self):         # AM-12 §2
        frames = (frame(1), frame(2, {}), frame(3, source=V2), frame(4, {}, source=V2), frame(5, model_type="image"),
                  frame(6), frame(7, **HALF))
        seen = []
        real = advertised_detection.analyze_advertised_history

        def recording(history, *, now):
            seen.append((history, now))
            return real(history, now=now)
        with mock.patch.object(changes_ci_v1, "analyze_advertised_history", recording):
            made = project(*frames)
        self.assertEqual(seen, [(frames[:count], frames[count - 1].snapshot.completed_at) for count in range(1, 8)])
        self.assertEqual(lives(made), [(6, 7, 7, None)])
        reduction = reduce(*frames)
        self.assertEqual(runs(reduction.offers[0]), [(1, 1, CR.ABSENT, 0), (6, 6, CR.CONTENT_CHANGED, 1),
                                                     (7, 7, CR.OPEN, 1)])               # the barriers are present
        self.assertEqual(changes_ci_v1.prefix_reports(frames),
                         tuple(real(frames[:count], now=frames[count - 1].snapshot.completed_at)
                               for count in range(1, 8)))
        self.assertEqual(changes_ci_v1.prefix_reports(()), ())
        with self.assertRaises(TypeError): changes_ci_v1.prefix_reports(list(frames))

    def test_pr2_changes_equal_the_deduplicated_legacy_prefix_events(self):         # AM-12 §2–§3, §6
        rng = random.Random(12)
        total = 0
        reasons = set()
        for _ in range(40):
            frames = history(rng, rng.randint(1, 9))
            reduction = reduce(*frames)
            made = changes_ci_v1.project(frames, reduction)
            offers = {offer.offer_id: offer for offer in reduction.offers}
            position = {f.snapshot.id: index for index, f in enumerate(frames)}
            total += len(made)
            reasons |= {c.legacy.cleared_by for c in made}
            for count in range(1, len(frames) + 1):
                legacy_report = advertised_detection.analyze_advertised_history(
                    frames[:count], now=frames[count - 1].snapshot.completed_at)
                expected = {}
                for item in legacy_report.offerings:
                    event = item.decrease_event
                    if event is not None:
                        expected[offer_id(policy.offer_key(item.offering_id))] = (
                            event.previous_snapshot_id, event.current_snapshot_id, event.observed_at,
                            event.previous_quote.input_usd_per_million, event.current_quote.input_usd_per_million,
                            event.previous_quote.output_usd_per_million, event.current_quote.output_usd_per_million,
                            event.input.percentage, event.output.percentage)
                carried = {c.offer_id: (c.from_snapshot_id, c.to_snapshot_id, c.observed_at,
                                        c.dimension_changes[0].previous, c.dimension_changes[0].current,
                                        c.dimension_changes[1].previous, c.dimension_changes[1].current,
                                        c.dimension_changes[0].percentage, c.dimension_changes[1].percentage)
                           for c in made
                           if position[c.to_snapshot_id] < count <= position[c.legacy.active_through_snapshot_id] + 1}
                self.assertEqual(carried, expected)
                self.assertEqual(changes_ci_v1.project(frames[:count], reduce(*frames[:count])),
                                 tuple(self.clipped(c, frames, count) for c in made if position[c.to_snapshot_id] < count))
            for item in made:                                                        # the mapping to occurrences
                before = offers[item.offer_id].occurrences[item.from_occurrence]
                after = offers[item.offer_id].occurrences[item.to_occurrence]
                self.assertEqual((before.last_snapshot_id, before.close_reason, after.first_snapshot_id,
                                  after.first_observed_at, after.presence_episode),
                                 (item.from_snapshot_id, CR.CONTENT_CHANGED, item.to_snapshot_id, item.observed_at,
                                  before.presence_episode))
                self.assertEqual({d.dimension: known(d.previous) for d in item.dimension_changes},
                                 amounts(before.state))
                self.assertEqual({d.dimension: known(d.current) for d in item.dimension_changes},
                                 amounts(after.state))
                (holder,) = [o for o in offers[item.offer_id].occurrences
                             if item.legacy.active_through_snapshot_id in [ref.snapshot_id for ref in o.evidence]]
                self.assertGreaterEqual(holder.occurrence_index, item.to_occurrence)
                self.assertEqual((holder.presence_episode, amounts(holder.state)),
                                 (after.presence_episode, amounts(after.state)))       # carried while unchanged
        self.assertGreater(total, 30)
        self.assertEqual(reasons, set(L) | {None})

    def clipped(self, item, frames, count):
        """``item`` as the history of the first ``count`` frames shows it."""
        position = {f.snapshot.id: index for index, f in enumerate(frames)}
        if position[item.legacy.active_through_snapshot_id] + 1 < count:
            return item
        if position[item.legacy.active_through_snapshot_id] + 1 == count:
            return dataclasses.replace(item, legacy=LegacyEvent(item.legacy.active_through_snapshot_id, None))
        return dataclasses.replace(item, legacy=LegacyEvent(frames[count - 1].snapshot.id, None))

    def test_v2_only_histories_have_no_legacy_events(self):                          # the basis of C40
        rng = random.Random(3)
        for _ in range(20):
            frames = tuple(frame(n, {name: dict(input_per_million=rng.choice(["1", "0.5", "0"]))
                                     for name in "AB" if rng.random() < 0.8}, source=V2)
                           for n in range(1, rng.randint(2, 7)))
            for item in changes_ci_v1.prefix_reports(frames):
                self.assertEqual([o.decrease_event for o in item.offerings], [None] * len(item.offerings))
            self.assertEqual(project(*frames), ())

    def test_a_history_the_legacy_analysis_rejects_raises_its_error(self):          # C34
        good = frame(1)
        row = good.observations[0]
        forged = SnapshotFrame(good.snapshot, (dataclasses.replace(
            row, advertised_quote=dataclasses.replace(row.advertised_quote, input_usd_per_million=Decimal("9"))),))
        self.assertEqual(len(reduce(forged).offers), 1)                              # the reducer alone accepts it
        with self.assertRaises(ValueError): project(forged)
        late = dataclasses.replace(frame(2).snapshot, started_at=T0 + 3 * DAY)
        with self.assertRaises(ValueError): project(frame(1), SnapshotFrame(late, frame(2).observations))

    def test_a_reduction_of_another_history_is_refused(self):
        frames = (frame(1), frame(2, **HALF))
        between = frame(9, {})
        between = SnapshotFrame(dataclasses.replace(between.snapshot, started_at=T0 + 36 * HOUR,
                                                    completed_at=T0 + 36 * HOUR), ())
        for other in (reduce(), reduce(frame(1)), reduce(frame(1), frame(2)), reduce(frame(2, **HALF)),
                      reduce(frame(0), frame(2, **HALF)),                           # it follows another snapshot
                      reduce(frame(1), between, frame(2, **HALF)),                  # a second presence episode
                      reduce(frame(1, {"B": {}}), frame(2, {"B": HALF})),
                      reduce(frame(1), frame(2, {}), frame(3, **HALF)),
                      reduce(frame(1), SnapshotFrame(dataclasses.replace(
                          frames[1].snapshot, completed_at=T0 + 2 * DAY + HOUR), tuple(dataclasses.replace(
                              row, observed_at=T0 + 2 * DAY + HOUR) for row in frames[1].observations)))):
            with self.subTest(offers=len(other.offers)), self.assertRaises(changes_ci_v1.LegacyProjectionError):
                changes_ci_v1.project(frames, other)
        self.assertTrue(issubclass(changes_ci_v1.LegacyProjectionError, RuntimeError))
        self.assertFalse(issubclass(changes_ci_v1.LegacyProjectionError, (ValueError, LookupError)))

    def test_an_unexplained_end_of_an_event_is_refused(self):
        frames = (frame(1), frame(2, **HALF), frame(3, **HALF))
        real = advertised_detection.analyze_advertised_history

        def dropping(history, *, now):
            made = real(history, now=now)
            if len(history) < 3:
                return made
            return dataclasses.replace(made, offerings=tuple(
                dataclasses.replace(item, decrease_event=None) for item in made.offerings))

        def renaming(history, *, now):
            made = real(history, now=now)
            if len(history) < 3:
                return made
            return dataclasses.replace(made, offerings=tuple(dataclasses.replace(
                item, decrease_event=None,
                reset_reason=advertised_detection.AdvertisedResetReason.FIRST_OBSERVATION) for item in made.offerings))

        def late(history, *, now):
            made = real(history, now=now)
            if len(history) != 2:
                return made
            return dataclasses.replace(made, offerings=tuple(
                dataclasses.replace(item, decrease_event=None) for item in made.offerings))
        for fake in (dropping, renaming, late):
            with self.subTest(fake=fake.__name__), mock.patch.object(changes_ci_v1, "analyze_advertised_history", fake):
                with self.assertRaises(changes_ci_v1.LegacyProjectionError): project(*frames)


# ---------------------------------------------------------------------------
# Entry points, the report and the semantic digest (C.15, D.2; AM-8 §4; PR-14, PR-15)

def report(*frames, now=None):
    now = max(f.snapshot.completed_at for f in frames) if now is None else now
    return interpret_frames({STREAM: tuple(frames)}, now=now)


M_FP, I_FP = "m" * 64, "i" * 64
CI_SEMANTIC_DIGEST = "0f520962431a8d248749b0344e861206f405b0517c9806ff5f08f57c4ae622f8"


class EntryPointTests(unittest.TestCase):
    def test_production_wiring(self):
        self.assertEqual(production_policies()[policy.POLICY], policy.interpret_row)
        made = production_projections()
        self.assertIs(type(made), dict)
        self.assertIs(made[policy.POLICY], changes_ci_v1.project)
        self.assertEqual(len(made), 2)                                               # U6e: and OpenRouter's
        made.clear()
        self.assertEqual(len(production_projections()), 2)                           # a fresh dict each time

    def test_a_v1_history_is_interpreted_with_its_changes(self):
        frames = (frame(1, {"A": {}, "B": {}}), frame(2, {"A": HALF, "B": {}}), frame(3, {"A": HALF, "B": {}}))
        made = interpret_frames({STREAM: frames}, now=T0 + 3 * DAY)
        (reduction,) = made.reductions
        self.assertEqual([(s.outcome, s.policy) for s in reduction.snapshots], [(SO.INTERPRETED, policy.POLICY)] * 3)
        self.assertEqual(made.changes, changes_ci_v1.project(frames, reduction))
        self.assertEqual(lives(made.changes), [(1, 2, 3, None)])
        self.assertEqual([e.status.current for e in made.evaluations], [True, True])
        facts = dict(classifications=made.classifications, zero_rate_facts=made.zero_rate_facts,
                     unresolved_programs=made.unresolved_programs, free_assessments=made.free_assessments)   # U6e
        self.assertEqual(made.semantic_digest, semantic_digest(made.manifest_digest, made.input_digest,
                                                               made.reductions, made.changes, **facts))
        self.assertNotEqual(made.semantic_digest,
                            semantic_digest(made.manifest_digest, made.input_digest, made.reductions, **facts))
        self.assertEqual(made.semantic_digest, CI_SEMANTIC_DIGEST)
        self.assertEqual(made, interpret_with(POLICY_MANIFEST, production_policies(), {STREAM: frames},
                                              now=T0 + 3 * DAY, projections=production_projections(),
                                              rules=production_rules()))

    def test_pr14_changes_do_not_depend_on_now(self):
        frames = (frame(1), frame(2, **HALF), frame(3, **HALF))
        fresh, stale = report(*frames, now=T0 + 3 * DAY), report(*frames, now=T0 + 90 * DAY)
        self.assertEqual(stale.changes, fresh.changes)
        self.assertEqual(lives(stale.changes), [(1, 2, 3, None)])
        self.assertEqual(stale.semantic_digest, fresh.semantic_digest)
        self.assertNotEqual(stale.evaluation_digest, fresh.evaluation_digest)
        self.assertEqual([e.status.primary_reason for e in stale.evaluations], [NotCurrentReason.STALE])

    def test_pr15_legacy_presence_is_not_current_status(self):                       # AM-12 §6
        frames = (frame(1), frame(2, **HALF))
        legacy_report = advertised_detection.analyze_advertised_history(frames, now=T0 + 90 * DAY)
        self.assertIs(legacy_report.offerings[0].presence, detection.Presence.CURRENT)
        made = report(*frames, now=T0 + 90 * DAY)
        self.assertEqual((made.offers[0].presence, made.evaluations[0].status.current), (P.PRESENT, False))
        unresolved = report(frame(1, available_until=None), frame(2, available_until=None, **HALF), now=T0 + 2 * DAY)
        self.assertEqual((len(unresolved.changes), unresolved.evaluations[0].status.current), (1, False))

    def test_the_projection_runs_only_for_a_history_bound_to_its_policy(self):       # C39
        refuse = mock.Mock(side_effect=AssertionError("the legacy analysis ran"))
        with mock.patch.object(changes_ci_v1, "analyze_advertised_history", refuse):
            pure_v2 = report(frame(1, source=V2), frame(2, source=V2, **HALF))
            empty = interpret_frames({STREAM: (), "openrouter": ()}, now=T0)
            self.assertEqual((pure_v2.changes, empty.changes), ((), ()))
            with self.assertRaises(AssertionError): report(frame(1, source=V2), frame(2))
            with self.assertRaises(AssertionError): report(frame(1, model_type="image"))
            unprojected = interpret_with(POLICY_MANIFEST, production_policies(), {STREAM: (frame(1), frame(2, **HALF))},
                                         now=T0 + 2 * DAY)
            self.assertEqual(unprojected.changes, ())
        with mock.patch.object(changes_ci_v1, "analyze_advertised_history",
                               wraps=advertised_detection.analyze_advertised_history) as spy:
            report(frame(1, source=V2), frame(2), frame(3, source=V2))
        self.assertEqual(spy.call_count, 3)

    def test_projections_argument(self):
        frames = {STREAM: (frame(1), frame(2, **HALF))}
        code = production_policies()

        def run(projections):
            return interpret_with(POLICY_MANIFEST, code, frames, now=T0 + 2 * DAY, projections=projections)
        self.assertEqual(run({}).changes, ())
        self.assertEqual(run(None).changes, ())
        self.assertEqual(run({ci_v2.POLICY: mock.Mock(side_effect=AssertionError("not bound"))}).changes, ())
        seen = []

        def recording(history, reduction):
            seen.append((history, reduction))
            return ()
        made = run({policy.POLICY: recording})
        self.assertEqual(seen, [(frames[STREAM], made.reductions[0])])
        for bad in ([], (), "x"):
            with self.assertRaises(TypeError): run(bad)
        with self.assertRaises(TypeError): run({"mpw-offers-ci-v1": changes_ci_v1.project})
        with self.assertRaises(TypeError): run({policy.POLICY: "project"})
        with self.assertRaises(TypeError): run({ci_v2.POLICY: "project"})          # checked even when never called
        with self.assertRaises(RegistryError): run({PolicyRef("mpw-offers-ci-v1", 2): changes_ci_v1.project})
        (good,) = run(production_projections()).changes
        for returned in ([good], good, None, (good, "x")):
            with self.subTest(returned=type(returned).__name__), self.assertRaises(PolicyContractError):
                run({policy.POLICY: lambda history, reduction: returned})
        with self.assertRaises(ValueError):                                          # a change for no offer
            run({policy.POLICY: lambda history, reduction: (dataclasses.replace(good, offer_id="mpwo1:" + "0" * 64),)})
        two = {STREAM: (frame(1, {"X": {}, "Y": {}}), frame(2, {"X": HALF, "Y": HALF}))}
        ordered = interpret_frames(two, now=T0 + 2 * DAY).changes
        backwards = interpret_with(POLICY_MANIFEST, code, two, now=T0 + 2 * DAY, projections={
            policy.POLICY: lambda history, reduction: tuple(reversed(changes_ci_v1.project(history, reduction)))})
        self.assertEqual((len(ordered), backwards.changes), (2, ordered))            # the report sorts them

    def test_frames_reach_the_projection_in_storage_order(self):
        frames = (frame(3, {"B": HALF, "A": HALF}), frame(1, {"B": {}, "A": {}}), frame(2, {"A": HALF, "B": {}}))
        made = interpret_frames({STREAM: frames}, now=T0 + 3 * DAY)
        ordered = interpret_frames({STREAM: (frames[1], frames[2], frames[0])}, now=T0 + 3 * DAY)
        self.assertEqual(made, ordered)
        self.assertEqual(sorted(lives(made.changes)), [(1, 2, 3, None), (2, 3, 3, None)])

    def test_report_record_rules(self):
        good = report(frame(1, {"A": {}, "B": {}}), frame(2, {"A": HALF, "B": HALF}), frame(3, {"A": HALF, "B": HALF}))
        first, second = good.changes
        self.assertLess(first.offer_id, second.offer_id)
        for changes in [(second, first), (first, first), (dataclasses.replace(first, offer_id="mpwo1:" + "0" * 64),),
                        (dataclasses.replace(first, from_occurrence=1, to_occurrence=2),),
                        (dataclasses.replace(first, from_snapshot_id=3),),
                        (dataclasses.replace(first, to_snapshot_id=3),),
                        (dataclasses.replace(first, observed_at=T0 + 3 * DAY),)]:
            with self.subTest(changes=repr(changes)[:50]), self.assertRaises(ValueError):
                dataclasses.replace(good, changes=changes)
        for changes in ([first, second], (first, "x"), None):
            with self.subTest(changes=repr(changes)[:50]), self.assertRaises(TypeError):
                dataclasses.replace(good, changes=changes)
        self.assertEqual(dataclasses.replace(good, changes=(first,)).changes, (first,))
        gap = report(frame(1), frame(2, {}), frame(3, **HALF))
        (offer,) = gap.offers
        across = ObservedPriceChange(offer.offer_id, 0, 1, 1, 3, T0 + 3 * DAY, first.dimension_changes,
                                     ChangeAggregate.DECREASE, False, None, 0, 0)
        with self.assertRaises(ValueError): dataclasses.replace(gap, changes=(across,))     # two presence episodes

    def test_semantic_digest_covers_every_field_of_a_change(self):
        good = report(frame(1, {"A": {}, "B": {}}), frame(2, {"A": HALF, "B": HALF}), frame(3, {"A": HALF, "B": HALF}))
        first, second = good.changes

        def fingerprint(changes):
            streamed = semantic_digest(M_FP, I_FP, good.reductions, changes)
            self.assertEqual(streamed, digest("mpw-semantic-v1", semantic_tree(M_FP, I_FP, good.reductions, changes)))
            return streamed
        part = first.dimension_changes[0]
        variants = [(), (first,), (second,), (first, second),
                    (dataclasses.replace(first, context_changed=True), second),
                    (dataclasses.replace(first, legacy=None), second),
                    (dataclasses.replace(first, legacy=LegacyEvent(2, None)), second),
                    (dataclasses.replace(first, legacy=LegacyEvent(3, L.ABSENCE)), second),
                    (dataclasses.replace(first, legacy=LegacyEvent(3, L.INCREASE)), second),
                    (dataclasses.replace(first, dimension_changes=(dataclasses.replace(
                        part, percentage=Decimal("49")), first.dimension_changes[1])), second),
                    (dataclasses.replace(first, dimension_changes=(dataclasses.replace(
                        part, previous=Decimal("3")), first.dimension_changes[1])), second),
                    (dataclasses.replace(first, dimension_changes=(dataclasses.replace(
                        part, percentage_status=PercentageStatus.ROUNDED), first.dimension_changes[1])), second),
                    (dataclasses.replace(first, dimension_changes=(part,)), second)]
        self.assertEqual(len({fingerprint(changes) for changes in variants}), len(variants))
        self.assertEqual(semantic_digest(M_FP, I_FP, good.reductions), fingerprint(()))
        text = encode_tagged(semantic_tree(M_FP, I_FP, good.reductions, (first,)))
        self.assertTrue(text.endswith(',["a",[' + encode_tagged(tag(first)) + ']]' + ',["a",[]]' * 4 + ']]'))   # U6e
        with mock.patch.object(interpret, "semantic_tree", side_effect=AssertionError("whole tree built")):
            interpret.semantic_digest(M_FP, I_FP, good.reductions, good.changes)
        for function in (semantic_digest, semantic_tree):
            with self.assertRaises(ValueError): function(M_FP, I_FP, good.reductions, (second, first))
            with self.assertRaises(ValueError): function(M_FP, I_FP, (), (first,))
            with self.assertRaises(TypeError): function(M_FP, I_FP, good.reductions, [first])
            with self.assertRaises(TypeError): function(M_FP, I_FP, good.reductions, (tag(first),))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.connection = storage.open_database(os.path.join(self.directory.name, "a.sqlite"))
        self.addCleanup(self.connection.close)

    def write(self, n, source=V1, **changes):
        at = T0 + n * DAY
        row = dict(id="A", model_type="text", input_per_million="1", output_per_million="2", discount_percent="0")
        if source is V2:
            row.update(endpoint="/v1/chat/completions", supported_endpoints=[])
        row.update(changes)
        parsed = legacy.parse_catalog(json.dumps({"models": [row]}), observed_at=at, source=source)
        self.assertTrue(parsed.accepted)
        storage.write_snapshot(self.connection, provider=STREAM, started_at=at, completed_at=at, source=source,
                               observations=parsed.observations)

    def test_a_stored_v1_history_gives_the_same_result_as_its_frames(self):
        self.write(1)
        self.write(2, **HALF)
        self.write(3, available_until=None, **HALF)
        self.write(4, source=V2)
        stored = read_offers(self.connection, providers=(STREAM,), now=T0 + 4 * DAY)
        direct = report(frame(1), frame(2, **HALF), frame(3, available_until=None, **HALF), frame(4, source=V2),
                        now=T0 + 4 * DAY)
        self.assertEqual([(o.offer_id, [x.content_digest for x in o.occurrences], o.presence) for o in stored.offers],
                         [(o.offer_id, [x.content_digest for x in o.occurrences], o.presence) for o in direct.offers])
        self.assertEqual(lives(stored.changes), [(1, 2, 2, L.BASIS_CHANGED)])
        self.assertEqual(stored.changes, direct.changes)
        self.assertEqual(stored.semantic_digest, direct.semantic_digest)
        (offer,) = stored.offers
        self.assertEqual(runs(offer), [(1, 1, CR.CONTENT_CHANGED, 0), (2, 2, CR.CONTENT_CHANGED, 0),
                                       (3, 3, CR.UNINTERPRETABLE, 0)])
        self.assertIs(offer.presence, P.LATEST_EVIDENCE_ONLY)

if __name__ == "__main__":
    unittest.main()

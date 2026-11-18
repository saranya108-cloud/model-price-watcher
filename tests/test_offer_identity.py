"""Gate 1b U1: offer key, offer_id (C.4, AM-7 §1) and content_digest (AM-8 §3)."""

import dataclasses
import unittest
from datetime import datetime, timezone

from model_price_watcher.offers.canonical import encode_tagged
from model_price_watcher.offers.identity import identity_tree, offer_id
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, DiscriminatorKind, ModelRef, OfferKey, ProductDiscriminator,
)
from model_price_watcher.offers.values import known, missing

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


if __name__ == "__main__":
    unittest.main()

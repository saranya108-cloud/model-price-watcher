"""Offer identity (AM-7 §1) and commercial-content digest (AM-8 §3)."""

from __future__ import annotations

from .canonical import Tagged, digest
from .model import OfferKey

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

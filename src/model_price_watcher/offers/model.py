"""Offer domain records for Gate 1b U1 (Revision 2 §C.3–C.6, AM-7 §1).

Only the types U1 needs live here (D11). Identity strings are exact: nothing
is normalized, case-folded, stripped or parsed.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from .values import Value

IDENTITY_SCHEME = "mpw-offer-identity-v1"


def _require_identity_text(name: str, value: object) -> None:
    if type(value) is not str:
        raise TypeError(f"{name} must be str")
    if not value.strip():
        raise ValueError(f"{name} must be nonblank")
    if "\x00" in value:
        raise ValueError(f"{name} must not contain NUL")


class DiscriminatorKind(enum.Enum):
    EXECUTION_MODE_PRODUCT = "execution_mode_product"
    SERVICE_TIER_PRODUCT = "service_tier_product"
    PRICING_VARIANT_PRODUCT = "pricing_variant_product"
    ROUTE_PRODUCT = "route_product"
    SUBSCRIPTION_PRODUCT = "subscription_product"


@dataclass(frozen=True)
class ProductDiscriminator:
    kind: DiscriminatorKind
    value: str

    def __post_init__(self) -> None:
        if type(self.kind) is not DiscriminatorKind:
            raise TypeError("kind must be a DiscriminatorKind")
        _require_identity_text("discriminator value", self.value)


@dataclass(frozen=True)
class OfferKey:
    scheme: str
    seller_id: str
    commercial_channel_id: str
    exact_provider_catalog_id: str
    product_discriminator: ProductDiscriminator | None

    def __post_init__(self) -> None:
        if self.scheme != IDENTITY_SCHEME or type(self.scheme) is not str:
            raise ValueError(f"scheme must be {IDENTITY_SCHEME!r}")
        _require_identity_text("seller_id", self.seller_id)
        _require_identity_text("commercial_channel_id", self.commercial_channel_id)
        _require_identity_text("exact_provider_catalog_id", self.exact_provider_catalog_id)
        if self.product_discriminator is not None and type(self.product_discriminator) is not ProductDiscriminator:
            raise TypeError("product_discriminator must be a ProductDiscriminator or None")


@dataclass(frozen=True)
class ModelRef:
    seller_id: str
    commercial_channel_id: str
    exact_provider_catalog_id: str
    display_name: Value

    def __post_init__(self) -> None:
        _require_identity_text("seller_id", self.seller_id)
        _require_identity_text("commercial_channel_id", self.commercial_channel_id)
        _require_identity_text("exact_provider_catalog_id", self.exact_provider_catalog_id)
        if type(self.display_name) is not Value:
            raise TypeError("display_name must be a Value")

    def same_model(self, other: ModelRef) -> bool:
        """Exact equality of the three key fields; display_name never matters."""
        if type(other) is not ModelRef:
            raise TypeError("same_model compares ModelRef instances")
        return (self.seller_id == other.seller_id
                and self.commercial_channel_id == other.commercial_channel_id
                and self.exact_provider_catalog_id == other.exact_provider_catalog_id)

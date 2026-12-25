"""Standalone push gateway: forwards opaque ciphertext to a push provider.

This package is a separate service, not a part of the household core. It imports nothing from
the rest of ``pebbo``, opens no database, file or socket, and nothing in the core imports or
starts it (see ``docs/push-gateway.md`` and decision 131). It handles bounded routing metadata
and ciphertext it cannot read. The encryption and the integration into the core follow
separately, as do the adapters for the real providers.
"""

from pebbo.pushgateway.grants import GrantStore, IssuedGrant
from pebbo.pushgateway.http import gateway_app
from pebbo.pushgateway.limits import GatewayLimits
from pebbo.pushgateway.providers import (
    PROVIDERS,
    ProviderPush,
    ProviderResult,
    ProviderStatus,
    PushProvider,
)
from pebbo.pushgateway.service import Outcome, PushGateway, PushRequest, SendResult

__all__ = [
    "PROVIDERS",
    "GatewayLimits",
    "GrantStore",
    "IssuedGrant",
    "Outcome",
    "ProviderPush",
    "ProviderResult",
    "ProviderStatus",
    "PushGateway",
    "PushProvider",
    "PushRequest",
    "SendResult",
    "gateway_app",
]

"""Short-lived permissions to send, kept in memory only.

A grant allows one instance to send to one device through one provider until it expires or is
revoked. The gateway keeps neither the credential nor the device's push address: both are stored
as keyed hashes (HMAC-SHA-256 from the standard library, with a key that exists only in this
process). A restart forgets every grant.
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field

from pebbo.pushgateway import fields
from pebbo.pushgateway.limits import GatewayLimits
from pebbo.pushgateway.providers import PROVIDERS


class GrantRefused(ValueError):
    """A grant was not issued. The message names the reason and never a value."""


@dataclass
class GrantState:
    """Kept only by the grant and any requests still using it."""

    revoked: bool = False
    window_end: float = 0.0
    requests: int = 0
    in_flight: int = 0


@dataclass(frozen=True)
class Grant:
    """What the gateway keeps about a permission. It contains no secret, and its text form no instance."""

    grant_id: str
    provider: str
    expires_at: float
    instance: str = field(repr=False)
    target_hash: bytes = field(repr=False)
    state: GrantState = field(default_factory=GrantState, repr=False, compare=False)


@dataclass(frozen=True)
class IssuedGrant:
    """A new grant with its credential, which is shown once and never stored."""

    grant_id: str
    expires_in: float
    credential: str = field(repr=False)


class GrantStore:
    """Issues, checks and revokes grants. Not shared between processes and never written out."""

    def __init__(self, limits: GatewayLimits, clock: Callable[[], float]) -> None:
        self._limits = limits
        self._clock = clock
        self._key = secrets.token_bytes(32)
        self._by_credential: dict[bytes, Grant] = {}
        self._by_id: dict[str, bytes] = {}

    def __repr__(self) -> str:
        return f"GrantStore(grants={len(self._by_id)})"

    def fingerprint(self, purpose: str, *parts: str) -> bytes:
        """A keyed hash that is only comparable inside this process."""
        digest = hmac.new(self._key, purpose.encode(), hashlib.sha256)
        for part in parts:
            data = part.encode()
            digest.update(len(data).to_bytes(4, "big"))
            digest.update(data)
        return digest.digest()

    def issue(self, *, instance: str, provider: str, target: str, ttl: float) -> IssuedGrant:
        """Allow ``instance`` to send to the device ``target`` of ``provider`` for ``ttl`` seconds."""
        if provider not in PROVIDERS:
            raise GrantRefused("Unknown provider")
        if not fields.is_id(instance) or not fields.is_target(target):
            raise GrantRefused("The instance or the device has an invalid form")
        if (
            isinstance(ttl, bool)
            or not isinstance(ttl, int | float)
            or not 0 < ttl <= self._limits.max_grant_ttl
        ):
            raise GrantRefused("The lifetime of a grant is out of range")
        self._forget_expired()
        if len(self._by_id) >= self._limits.max_grants:
            raise GrantRefused("Too many grants")
        credential = secrets.token_urlsafe(32)
        grant = Grant(
            grant_id=secrets.token_urlsafe(9),
            instance=instance,
            provider=provider,
            expires_at=self._clock() + ttl,
            target_hash=self.fingerprint("target", provider, target),
        )
        credential_hash = self.fingerprint("credential", credential)
        self._by_credential[credential_hash] = grant
        self._by_id[grant.grant_id] = credential_hash
        return IssuedGrant(grant_id=grant.grant_id, expires_in=ttl, credential=credential)

    def lookup(self, credential: str) -> Grant | None:
        """The valid grant of a credential. Unknown, expired and revoked ones look the same."""
        grant = self._by_credential.get(self.fingerprint("credential", credential))
        if grant is None or not self.valid(grant):
            return None
        return grant

    def valid(self, grant: Grant) -> bool:
        """Whether this grant still exists and has not expired, as of now."""
        credential_hash = self._by_id.get(grant.grant_id)
        if credential_hash is None or self._by_credential.get(credential_hash) is not grant:
            return False
        if self._clock() >= grant.expires_at:
            self._drop(grant.grant_id)
            return False
        return True

    def allows(self, grant: Grant, *, instance: str, provider: str, target: str) -> bool:
        """Whether the grant is bound to exactly this instance, provider and device."""
        same_instance = hmac.compare_digest(grant.instance.encode(), instance.encode())
        same_provider = hmac.compare_digest(grant.provider.encode(), provider.encode())
        same_target = hmac.compare_digest(grant.target_hash, self.fingerprint("target", provider, target))
        return same_instance and same_provider and same_target

    def revoke(self, grant_id: str) -> bool:
        """Withdraw one grant. Requests already waiting are stopped before they are sent."""
        return self._drop(grant_id, revoked=True)

    def revoke_instance(self, instance: str) -> int:
        """Withdraw every grant of an instance and return how many there were."""
        ids = [grant.grant_id for grant in list(self._by_credential.values()) if grant.instance == instance]
        return sum(self.revoke(grant_id) for grant_id in ids)

    def count(self) -> int:
        self._forget_expired()
        return len(self._by_id)

    def _drop(self, grant_id: str, *, revoked: bool = False) -> bool:
        credential_hash = self._by_id.pop(grant_id, None)
        if credential_hash is None:
            return False
        grant = self._by_credential.pop(credential_hash)
        # A waiter must distinguish explicit withdrawal from a later natural expiry.
        grant.state.revoked = revoked
        return True

    def _forget_expired(self) -> None:
        now = self._clock()
        for grant in list(self._by_credential.values()):
            if now >= grant.expires_at:
                self._drop(grant.grant_id)

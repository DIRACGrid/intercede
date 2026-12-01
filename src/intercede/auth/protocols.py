"""The public protocol for a ``CredentialProvider``."""

from __future__ import annotations

from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from intercede.auth.models import Credential, CredentialRequirements

__all__ = ["CredentialProvider"]


@runtime_checkable
class CredentialProvider(Protocol):
    """The protocol any consumer's own credential provider must satisfy.

    The consumer creates the provider, shares it between backends and closes
    it: interCEde never closes a provider, because it did not create it. A
    backend calls ``get`` at the start of every operation and keeps nothing:
    where a credential comes from, and whether one is reused (a token with
    more scopes than asked for, for instance), is the provider's choice.
    """

    async def get(self, requirements: CredentialRequirements) -> Credential:
        """Return the credential a backend needs.

        Args:
            requirements: The resource, the kind of credential it takes, and
                for a token the scopes and validity the operation about to run
                needs.

        Returns:
            One credential of ``requirements.kind``.

        Raises:
            Exception: Anything raised here fails the whole operation: the
                backend reports it as an ``AuthenticationError``, never as a
                per-job outcome.
        """
        ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

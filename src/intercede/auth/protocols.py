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
                for a token its audience, the scopes the operation about to run
                needs and how long interCEde suggests it lasts.

        Returns:
            One credential of ``requirements.kind``.

        Raises:
            CredentialUnavailableError: No credential can be had: the source
                could not be reached, refused to issue one, or holds none for
                these requirements.
            Exception: Anything else also fails the whole operation, never a
                single job: the backend reports it as a
                ``CredentialUnavailableError``.
        """
        ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

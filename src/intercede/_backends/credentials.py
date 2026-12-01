"""What a backend asks its credential provider for, and what it accepts back.

At the start of every operation, a backend turns its configuration and the
operation into requirements with ``credential_requirements`` and asks its provider
with ``get_credential``. It keeps nothing between operations: where credentials
come from, whether one is reused, and how they are renewed is the consumer's
business, inside its provider.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import StrEnum

from intercede.auth.models import (
    BearerToken,
    Credential,
    CredentialRequirements,
    SSHPassword,
    SSHPrivateKey,
)
from intercede.auth.protocols import CredentialProvider
from intercede.config import (
    ARCConfig,
    BackendConfig,
    BatchSSHConfig,
    HTCondorCEConfig,
)
from intercede.exceptions import AuthenticationError, InterCEdeError

# What each configured SSH auth mode asks the credential provider for.
# "agent" is absent on purpose: an SSH agent holds the key, so nothing is asked.
AUTH_KINDS: dict[str, type[Credential]] = {
    "key": SSHPrivateKey,
    "password": SSHPassword,
}


class Operation(StrEnum):
    """What a backend is about to do, which decides what its token must allow."""

    SUBMIT = "submit"
    STATUS = "status"
    OUTPUT = "output"
    KILL = "kill"
    PURGE = "purge"
    DIAGNOSTICS = "diagnostics"


# What a token must allow, and for how long, per operation: the same for every
# CE. The scopes are the WLCG token profile's. Submit and output may move large
# files, so their tokens must last; the others are quick, and get the ten minutes
# DIRAC's SiteDirector asks for.
TOKEN_NEEDS: dict[Operation, tuple[frozenset[str], timedelta]] = {
    Operation.SUBMIT: (frozenset({"compute.create"}), timedelta(hours=1)),
    Operation.STATUS: (frozenset({"compute.read"}), timedelta(minutes=10)),
    Operation.OUTPUT: (frozenset({"compute.read"}), timedelta(hours=1)),
    Operation.KILL: (frozenset({"compute.cancel"}), timedelta(minutes=10)),
    Operation.PURGE: (frozenset({"compute.cancel"}), timedelta(minutes=10)),
    Operation.DIAGNOSTICS: (frozenset({"compute.read"}), timedelta(minutes=10)),
}


def credential_requirements(
    config: BackendConfig, operation: Operation
) -> CredentialRequirements | None:
    """Say what a backend must ask its provider for, before an operation.

    Args:
        config: The backend's validated configuration.
        operation: The operation about to run. It decides a token's scopes and
            validity; the other kinds are the same for every operation.

    Returns:
        What to ask for, or None when the backend needs no credential: it runs
        on this host, or an SSH agent holds the key.
    """
    if isinstance(config, ARCConfig | HTCondorCEConfig):
        scopes, valid_for = TOKEN_NEEDS[operation]
        return CredentialRequirements(
            resource=config.endpoint,
            kind=BearerToken,
            scopes=scopes,
            valid_for=valid_for,
        )
    if isinstance(config, BatchSSHConfig) and config.auth != "agent":
        # The resource is the login, ``user@host:port``: a provider finds the key
        # or password by it, and the same host can take different users.
        return CredentialRequirements(
            resource=f"{config.user}@{config.host}:{config.port}",
            kind=AUTH_KINDS[config.auth],
        )
    return None


async def get_credential(
    provider: CredentialProvider,
    requirements: CredentialRequirements,
    *,
    now: datetime | None = None,
) -> Credential:
    """Ask ``provider`` for a credential, and check what it returns.

    Only the kind and the expiry are checked: a token is opaque to interCEde, so
    its scopes and audience are left to the provider and the CE.

    Args:
        provider: The consumer's provider.
        requirements: What the backend needs for the operation about to run.
        now: The current time; tests pass a fixed one.

    Returns:
        The credential to authenticate with.

    Raises:
        AuthenticationError: The provider failed, returned something other than
            the required kind, or returned a credential that has already expired.
            Always a failure of the whole operation, never a per-job outcome.
    """
    try:
        credential = await provider.get(requirements)
    except InterCEdeError:
        raise  # already typed, e.g. an AuthenticationError from the provider
    except Exception as exc:
        # Only the type: the provider's message may hold a token or a secret URL.
        # The exception itself stays available as __cause__.
        raise AuthenticationError(
            f"the credential provider failed for {requirements.resource} "
            f"with {type(exc).__name__}"
        ) from exc

    if not isinstance(credential, requirements.kind):
        raise AuthenticationError(
            f"the credential provider returned a {type(credential).__name__} "
            f"for {requirements.resource}, not a {requirements.kind.__name__}"
        )
    # One that expires sooner than asked is still tried: the CE decides.
    # One already expired cannot authenticate anything.
    if credential.expires_at is not None and credential.expires_at <= (
        now or datetime.now(UTC)
    ):
        raise AuthenticationError(
            f"the credential provider returned an expired credential "
            f"for {requirements.resource}"
        )
    return credential

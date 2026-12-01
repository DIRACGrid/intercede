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
from urllib.parse import SplitResult, urlsplit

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
from intercede.exceptions import (
    AuthenticationError,
    InterCEdeError,
    ResourceUnavailableError,
)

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


# The ports a CE listens on when its endpoint names none, as DIRAC assumes.
HTCONDOR_CE_PORT = 9619
ARC_PORT = 443

# What a token must allow per operation, and how long interCEde suggests it lasts:
# the same for every CE. One token serves the whole operation, so it has every
# scope (the WLCG token profile's) the operation needs: submit creates jobs and
# uploads their inputs (compute.modify); kill and purge read the jobs' states
# before cancelling them. The validity is only a suggestion to the provider (see
# CredentialRequirements.valid_for). Submit may move large files, so an hour.
# Output is collected one job at a time, each transfer with a token of its own,
# so its token lasts as long as one transfer may take: the backend's
# transfer_timeout_s (None here). The others are quick, and get the ten minutes
# DIRAC's SiteDirector asks for.
_READ = frozenset({"compute.read"})
_CANCEL = frozenset({"compute.read", "compute.cancel"})
TOKEN_NEEDS: dict[Operation, tuple[frozenset[str], timedelta | None]] = {
    Operation.SUBMIT: (
        frozenset({"compute.create", "compute.modify"}),
        timedelta(hours=1),
    ),
    Operation.STATUS: (_READ, timedelta(minutes=10)),
    Operation.OUTPUT: (_READ, None),
    Operation.KILL: (_CANCEL, timedelta(minutes=10)),
    Operation.PURGE: (_CANCEL, timedelta(minutes=10)),
    Operation.DIAGNOSTICS: (_READ, timedelta(minutes=10)),
}


def credential_requirements(
    config: BackendConfig, operation: Operation | None = None
) -> CredentialRequirements | None:
    """Say what a backend must ask its provider for, before an operation.

    Args:
        config: The backend's validated configuration.
        operation: The operation about to run, which decides a token's scopes
            and suggested validity (for output, the configured
            ``transfer_timeout_s``). Required for a CE; the other kinds are the
            same for every operation, so an SSH transport, which logs in without
            knowing what for, leaves it out.

    Returns:
        What to ask for, or None when the backend needs no credential: it runs
        on this host, or an SSH agent holds the key.

    Raises:
        TypeError: A CE's requirements were asked for without an operation.
    """
    if isinstance(config, ARCConfig | HTCondorCEConfig):
        if operation is None:
            raise TypeError("a CE's token depends on the operation it is for")
        scopes, valid_for = TOKEN_NEEDS[operation]
        if valid_for is None:  # one output transfer, which the config bounds
            valid_for = timedelta(seconds=config.transfer_timeout_s)
        return CredentialRequirements(
            resource=config.endpoint,
            kind=BearerToken,
            audience=audience(config),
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


def audience(config: ARCConfig | HTCondorCEConfig) -> str:
    """Say who a CE's token is for, in the form that CE checks.

    It is the endpoint's host and port, whether the endpoint names the port or
    not: ``host:port`` for an HTCondor-CE, ``https://host:port`` for an ARC CE.

    Args:
        config: The CE's validated configuration.

    Returns:
        The audience a token for this CE must carry.
    """
    if isinstance(config, HTCondorCEConfig):
        endpoint = urlsplit(f"//{config.endpoint}")
        return _host_and_port(endpoint, HTCONDOR_CE_PORT)
    url = config.endpoint if "//" in config.endpoint else f"https://{config.endpoint}"
    endpoint = urlsplit(url)
    return f"https://{_host_and_port(endpoint, ARC_PORT)}"


def _host_and_port(endpoint: SplitResult, default: int) -> str:
    try:
        has_port = endpoint.port is not None
    except ValueError:  # not a port: left as configured, for the CE to refuse
        has_port = True
    return endpoint.netloc if has_port else f"{endpoint.netloc}:{default}"


async def get_credential(
    provider: CredentialProvider,
    requirements: CredentialRequirements,
    *,
    now: datetime | None = None,
) -> Credential:
    """Ask ``provider`` for a credential, and check what it returns.

    Only the kind and the expiry are checked: a token is opaque to interCEde, so
    its audience and scopes are left to the provider and the CE.

    Args:
        provider: The consumer's provider.
        requirements: What the backend needs for the operation about to run.
        now: The current time; tests pass a fixed one.

    Returns:
        The credential to authenticate with.

    Raises:
        AuthenticationError: The provider refused, returned something other than
            the required kind, or returned a credential that has already expired.
        ResourceUnavailableError: The provider could not be reached, or failed
            in a way it did not say: worth trying again later, unlike a refusal.
        InterCEdeError: Whatever else the provider raised of interCEde's own,
            unchanged. Always a failure of the whole operation, never a per-job
            outcome.
    """
    try:
        credential = await provider.get(requirements)
    except InterCEdeError:
        raise  # already typed by the provider, e.g. an AuthenticationError
    except Exception as exc:
        # Only the type: the provider's message may hold a token or a secret URL.
        # The exception itself stays available as __cause__.
        raise ResourceUnavailableError(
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

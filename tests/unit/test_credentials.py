"""What a backend asks its provider for, and what it accepts back."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any, Self

import pytest

from intercede import AuthenticationError, InterCEdeError, validate_config
from intercede._backends.credentials import (
    TOKEN_NEEDS,
    Operation,
    credential_requirements,
    get_credential,
)
from intercede.auth import (
    BearerToken,
    Credential,
    CredentialRequirements,
    SSHPassword,
    SSHPrivateKey,
)

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
TOKEN_ONLY = CredentialRequirements(resource="ce:9619", kind=BearerToken)


def token(expires_in: timedelta | None = None) -> BearerToken:
    return BearerToken(
        value="t", expires_at=None if expires_in is None else NOW + expires_in
    )


class Recording:
    """A provider that returns whatever the test gives it, and counts calls."""

    def __init__(self, result: Any = None, error: BaseException | None = None) -> None:
        self.result = result
        self.error = error
        self.asked: list[CredentialRequirements] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    async def get(self, requirements: CredentialRequirements) -> Any:
        self.asked.append(requirements)
        if self.error is not None:
            raise self.error
        return self.result


class TestGetCredential:
    @pytest.mark.parametrize(
        "credential",
        [token(), token(timedelta(hours=1)), token(timedelta(seconds=1))],
        ids=["never-expires", "valid", "about-to-expire"],
    )
    async def test_returns_what_the_provider_gives(self, credential: Credential):
        provider = Recording(credential)
        assert await get_credential(provider, TOKEN_ONLY, now=NOW) is credential
        assert provider.asked == [TOKEN_ONLY]

    async def test_asks_again_every_time(self):
        # Nothing is kept: whether a token is reused is the provider's choice.
        provider = Recording(token(timedelta(hours=1)))
        await get_credential(provider, TOKEN_ONLY, now=NOW)
        await get_credential(provider, TOKEN_ONLY, now=NOW)
        assert provider.asked == [TOKEN_ONLY, TOKEN_ONLY]


class TestProviderFailures:
    """Every failure is a whole-operation AuthenticationError."""

    async def test_provider_raising_is_an_authentication_error(self):
        provider = Recording(error=RuntimeError("no token for s3cret-url"))
        with pytest.raises(AuthenticationError) as exc_info:
            await get_credential(provider, TOKEN_ONLY, now=NOW)
        assert isinstance(exc_info.value.__cause__, RuntimeError)
        message = str(exc_info.value)
        assert "ce:9619" in message and "RuntimeError" in message
        assert "s3cret" not in message  # the provider's text may hold a secret

    async def test_our_own_errors_pass_through_unchanged(self):
        error = InterCEdeError("x")
        with pytest.raises(InterCEdeError) as exc_info:
            await get_credential(Recording(error=error), TOKEN_ONLY, now=NOW)
        assert exc_info.value is error

    @pytest.mark.parametrize(
        ("result", "returned"),
        [
            (None, "NoneType"),
            ([token()], "list"),
            (SSHPassword(value="p"), "SSHPassword"),
        ],
        ids=["nothing", "several", "another-kind"],
    )
    async def test_anything_but_the_required_kind(self, result: Any, returned: str):
        with pytest.raises(
            AuthenticationError, match=f"returned a {returned} .*not a BearerToken"
        ):
            await get_credential(Recording(result), TOKEN_ONLY, now=NOW)

    @pytest.mark.parametrize(
        "expired_by", [timedelta(minutes=1), timedelta(0)], ids=["past", "now"]
    )
    async def test_an_expired_credential(self, expired_by: timedelta):
        provider = Recording(token(-expired_by))
        with pytest.raises(AuthenticationError, match="expired"):
            await get_credential(provider, TOKEN_ONLY, now=NOW)


# --------------------------------------------------------------------------
# From a configuration to what to ask the provider for
# --------------------------------------------------------------------------

ARC: dict[str, Any] = {"kind": "arc", "endpoint": "https://arc.example.org:443"}
CE: dict[str, Any] = {"kind": "htcondor-ce", "endpoint": "ce.example.org:9619"}
SSH: dict[str, Any] = {
    "kind": "batch",
    "transport": "ssh",
    "scheduler": "slurm",
    "host": "batch.example.org",
    "user": "dirac",
    "known_hosts": "batch.example.org ssh-ed25519 AAAAC3Nz...",
}


class TestCredentialRequirements:
    @pytest.mark.parametrize("base", [ARC, CE], ids=["arc", "htcondor-ce"])
    def test_a_ce_asks_for_a_token_for_its_endpoint(self, base: dict[str, Any]):
        requirements = credential_requirements(validate_config(base), Operation.SUBMIT)
        assert requirements is not None
        assert requirements.kind is BearerToken
        assert requirements.resource == base["endpoint"]

    @pytest.mark.parametrize(
        ("operation", "scope"),
        [
            (Operation.SUBMIT, "compute.create"),
            (Operation.STATUS, "compute.read"),
            (Operation.OUTPUT, "compute.read"),
            (Operation.KILL, "compute.cancel"),
            (Operation.PURGE, "compute.cancel"),
            (Operation.DIAGNOSTICS, "compute.read"),
        ],
    )
    def test_the_operation_decides_the_scopes(self, operation: Operation, scope: str):
        requirements = credential_requirements(validate_config(CE), operation)
        assert requirements is not None
        assert requirements.scopes == {scope}

    def test_the_operation_decides_how_long_the_token_lasts(self):
        config = validate_config(CE)
        submit = credential_requirements(config, Operation.SUBMIT)
        status = credential_requirements(config, Operation.STATUS)
        assert submit is not None and status is not None
        assert submit.valid_for == timedelta(hours=1)
        assert status.valid_for == timedelta(minutes=10)

    def test_every_operation_has_its_needs(self):
        assert set(TOKEN_NEEDS) == set(Operation)

    @pytest.mark.parametrize(
        ("auth", "kind"), [("key", SSHPrivateKey), ("password", SSHPassword)]
    )
    def test_ssh_asks_for_the_login(self, auth: str, kind: type):
        config = validate_config({**SSH, "auth": auth, "port": 2222})
        for operation in Operation:  # the same login for every operation
            requirements = credential_requirements(config, operation)
            assert requirements is not None
            assert requirements.kind is kind
            assert requirements.resource == "dirac@batch.example.org:2222"
            assert requirements.scopes == frozenset()
            assert requirements.valid_for is None

    @pytest.mark.parametrize(
        "data",
        [
            {**SSH, "auth": "agent"},
            {"kind": "batch", "transport": "local", "scheduler": "slurm"},
        ],
        ids=["ssh-agent", "local"],
    )
    def test_nothing_to_ask_for(self, data: dict[str, Any]):
        assert credential_requirements(validate_config(data), Operation.SUBMIT) is None

"""The public credential models a consumer of interCEde can use.

Credentials are immutable values. Secret material is held in pydantic's secret
types, so a credential cannot be printed or logged by accident: ``repr``,
``str`` and JSON all show ``**********``, and the content is only readable on
purpose, with ``get_secret_value()``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Self

from pydantic import (
    AwareDatetime,
    ConfigDict,
    SecretBytes,
    SecretStr,
    model_validator,
)

from intercede.models import _Model

__all__ = [
    "BearerToken",
    "Credential",
    "CredentialRequirements",
    "SSHPassword",
    "SSHPrivateKey",
]


# --------------------------------------------------------------------------
# Credential values
# --------------------------------------------------------------------------


class Credential(_Model):
    """Base of every credential: the one field the freshness check needs.

    Not used on its own: a provider returns one of the concrete kinds below.
    """

    # Added to _Model's settings: a value given by mistake may be the secret
    # itself, so no error message repeats one.
    model_config = ConfigDict(hide_input_in_errors=True, use_attribute_docstrings=True)

    expires_at: AwareDatetime | None = None
    """When the credential stops working, with a timezone, so it can be compared
    with the current time. None means it never expires, as for SSH secrets."""


class BearerToken(Credential):
    """A token for the channel to a CE. Opaque to interCEde."""

    value: SecretStr
    """The token itself."""


class SSHPrivateKey(Credential):
    """An SSH private key: the key itself, never a path on some host."""

    pem: SecretBytes
    """The private key, PEM-encoded."""

    passphrase: SecretStr | None = None
    """The passphrase the key is encrypted with, or None if it is not."""


class SSHPassword(Credential):
    """A password for an SSH login."""

    value: SecretStr
    """The password itself."""


# --------------------------------------------------------------------------
# What a backend asks for
# --------------------------------------------------------------------------


class CredentialRequirements(_Model):
    """What a backend asks its provider for.

    The backend computes it from its own configuration and keeps it to itself:
    a consumer only meets it as the argument to its provider's ``get``.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    resource: str
    """Which backend instance is asking, for a provider to look its credential up
    by: a CE's endpoint as configured, or an SSH login as ``user@host:port``."""

    kind: type[Credential]
    """The kind of credential needed: a backend authenticates with exactly one."""

    audience: str | None = None
    """For a token, who it is for, in the form the CE checks: ``host:port`` for
    an HTCondor-CE, ``https://host:port`` for an ARC CE. None for the other
    kinds."""

    scopes: frozenset[str] = frozenset()
    """For a token, the scopes of the operation about to run; empty for the
    other kinds."""

    valid_for: timedelta | None = None
    """For a token, how long interCEde suggests it lasts from now: long enough
    for the operation about to run. Only a suggestion: the provider may return
    a token that lasts longer or shorter. interCEde refuses only one that has
    already expired, as a ``CredentialUnavailableError``; one that runs out
    during the operation is refused by the CE, as an ``AuthenticationError``.
    None for the other kinds, which do not expire."""

    @model_validator(mode="after")
    def _concrete_kind(self) -> Self:
        if self.kind is Credential:
            raise ValueError("kind must be a concrete kind, not the Credential base")
        return self

    @model_validator(mode="after")
    def _positive_validity(self) -> Self:
        if self.valid_for is not None and self.valid_for <= timedelta(0):
            raise ValueError("valid_for must be positive")
        return self

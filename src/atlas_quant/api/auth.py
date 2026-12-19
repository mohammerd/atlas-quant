"""Provider-neutral identity resolution and authenticated-principal dependency."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas_quant.api.models import User, UserIdentity


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    """Internal principal built only after an upstream token has been verified."""

    user_id: UUID
    identity_provider: str
    subject: str


def resolve_verified_identity(
    session: Session,
    *,
    identity_provider: str,
    subject: str,
) -> AuthenticatedPrincipal | None:
    """Resolve a cryptographically verified external subject to an active Atlas user.

    This function does not verify tokens. An OIDC/JWT adapter must validate the
    signature, issuer, audience, expiry and token-use claims before calling it.
    Unknown identities and disabled users fail closed.
    """
    provider = identity_provider.strip()
    external_subject = subject.strip()
    if not provider or len(provider) > 160 or not external_subject or len(external_subject) > 255:
        return None

    statement = (
        select(UserIdentity, User)
        .join(User, User.id == UserIdentity.user_id)
        .where(
            UserIdentity.provider == provider,
            UserIdentity.subject == external_subject,
            User.is_active.is_(True),
        )
    )
    resolved = session.execute(statement).one_or_none()
    if resolved is None:
        return None

    identity, user = resolved
    return AuthenticatedPrincipal(
        user_id=user.id,
        identity_provider=identity.provider,
        subject=identity.subject,
    )


def require_authenticated_principal(request: Request) -> AuthenticatedPrincipal:
    """Require a principal installed by trusted, upstream identity-verification middleware.

    Client headers and request bodies are never accepted as identity evidence. Until
    an OIDC/JWT adapter installs the internal principal, protected API routes return 401.
    """
    principal = getattr(request.state, "atlas_principal", None)
    if not isinstance(principal, AuthenticatedPrincipal):
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal

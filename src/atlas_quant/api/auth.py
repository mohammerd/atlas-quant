"""Neon Managed Better Auth JWT verification and Atlas identity resolution."""
from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any
from uuid import UUID

import jwt
from fastapi import HTTPException, Request
from jwt import PyJWKClient, PyJWTError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from atlas_quant.api.models import User, UserIdentity


logger = logging.getLogger(__name__)

IDENTITY_PROVIDER = "neon_managed_better_auth"


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    """Internal principal built only after an upstream token has been verified."""

    user_id: UUID
    identity_provider: str
    subject: str


class InvalidAccessToken(Exception):
    """The supplied bearer token is invalid or expired."""


class AuthenticationProviderUnavailable(Exception):
    """The authentication provider could not be reached or inspected."""


class IdentityAccessDenied(Exception):
    """The verified identity is not approved for Atlas access."""


class NeonAuthTokenVerifier:
    """Verify Neon Managed Better Auth's short-lived EdDSA JWTs against its JWKS."""

    def __init__(self, *, jwks_url: str, issuer: str) -> None:
        self._jwks = PyJWKClient(jwks_url, cache_keys=True)
        self._issuer = issuer

    def verify(self, token: str) -> dict[str, Any]:
        """Verify signature, algorithm, issuer and required time/subject claims."""
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "EdDSA":
                raise InvalidAccessToken("unsupported token algorithm")
            signing_key = self._jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                signing_key,
                algorithms=["EdDSA"],
                issuer=self._issuer,
                audience=self._issuer,
                options={"require": ["exp", "iat", "iss", "sub", "aud"]},
                leeway=30,
            )
        except InvalidAccessToken as exc:
            logger.warning("Rejected Neon Auth access token: %s", str(exc))
            raise
        except PyJWTError as exc:
            # Keep the raw token and claims out of logs; the exception class is enough
            # to distinguish expiry, issuer, signature, and JWKS lookup failures.
            logger.warning(
                "Rejected Neon Auth access token during JWT verification: %s",
                type(exc).__name__,
            )
            raise InvalidAccessToken("invalid bearer token") from exc
        except (OSError, TimeoutError) as exc:
            raise AuthenticationProviderUnavailable from exc

        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip() or len(subject) > 255:
            raise InvalidAccessToken("invalid token subject")
        return claims


def resolve_verified_identity(
    session: Session,
    *,
    identity_provider: str,
    subject: str,
) -> AuthenticatedPrincipal | None:
    """Resolve a cryptographically verified external subject to an active Atlas user.

    This function does not verify tokens. The OIDC/JWT adapter must validate the
    signature, issuer, audience (when defined by the provider), expiry and token-use
    claims before calling it.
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


def _load_neon_auth_user(session: Session, subject: UUID) -> dict[str, object] | None:
    """Read verified profile and ban state from the branch-local Neon Auth schema."""
    row = session.execute(
        text(
            'SELECT email, name, "emailVerified" AS email_verified, '
            'COALESCE(banned, FALSE) AS banned '
            'FROM neon_auth."user" WHERE id = :subject'
        ),
        {"subject": subject},
    ).mappings().one_or_none()
    return dict(row) if row is not None else None


def _existing_identity(
    session: Session,
    *,
    identity_provider: str,
    subject: str,
) -> tuple[UserIdentity, User] | None:
    statement = (
        select(UserIdentity, User)
        .join(User, User.id == UserIdentity.user_id)
        .where(
            UserIdentity.provider == identity_provider,
            UserIdentity.subject == subject,
        )
    )
    return session.execute(statement).one_or_none()


def provision_verified_identity(
    session: Session,
    *,
    identity_provider: str,
    subject: str,
    email: str,
    display_name: str | None,
) -> AuthenticatedPrincipal:
    """Create or refresh an Atlas identity only from a verified Neon Auth user record."""
    existing = _existing_identity(
        session,
        identity_provider=identity_provider,
        subject=subject,
    )
    if existing is not None:
        identity, user = existing
        if not user.is_active:
            raise IdentityAccessDenied from None
        user.email = email
        user.display_name = display_name
        identity.email = email
        session.flush()
        return AuthenticatedPrincipal(user.id, identity.provider, identity.subject)

    nested = session.begin_nested()
    try:
        user = User(email=email, display_name=display_name)
        session.add(user)
        session.flush()
        identity = UserIdentity(
            user_id=user.id,
            provider=identity_provider,
            subject=subject,
            email=email,
        )
        session.add(identity)
        session.flush()
        nested.commit()
        return AuthenticatedPrincipal(user.id, identity.provider, identity.subject)
    except IntegrityError:
        nested.rollback()
        existing = _existing_identity(
            session,
            identity_provider=identity_provider,
            subject=subject,
        )
        if existing is None:
            raise
        identity, user = existing
        if not user.is_active:
            raise IdentityAccessDenied from None
        return AuthenticatedPrincipal(user.id, identity.provider, identity.subject)


def require_authenticated_principal(request: Request) -> AuthenticatedPrincipal:
    """Require a valid Neon Auth JWT and a verified account admitted by policy.

    Invite-only mode requires an exact email match in ATLAS_ALLOWED_USER_EMAILS.
    Open-registration mode admits any verified, non-banned Neon Auth account; the
    current-user endpoint then creates that user's own isolated Atlas workspace.

    Existing in-process principals remain available for trusted service integrations
    and tests. No request header or body field can install this internal principal.
    """
    principal = getattr(request.state, "atlas_principal", None)
    if isinstance(principal, AuthenticatedPrincipal):
        return principal

    authorization = request.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    verifier: NeonAuthTokenVerifier | None = getattr(
        request.app.state, "neon_auth_verifier", None
    )
    if verifier is None:
        raise HTTPException(
            status_code=503,
            detail={"status": "not_ready", "dependency": "authentication"},
        )

    try:
        claims = verifier.verify(token.strip())
    except InvalidAccessToken as exc:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except AuthenticationProviderUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail={"status": "not_ready", "dependency": "authentication"},
        ) from exc

    try:
        subject = UUID(str(claims["sub"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid token subject") from exc

    settings = request.app.state.settings
    allowed_emails = settings.allowed_user_email_set
    if not allowed_emails and not settings.open_registration:
        raise HTTPException(
            status_code=503,
            detail={"status": "not_ready", "dependency": "account_allowlist"},
        )

    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(
            status_code=503,
            detail={"status": "not_ready", "dependency": "database"},
        )

    try:
        with factory() as session:
            auth_user = _load_neon_auth_user(session, subject)
            if auth_user is None:
                raise HTTPException(status_code=401, detail="Authentication account not found")

            email_value = auth_user.get("email")
            name_value = auth_user.get("name")
            if not isinstance(email_value, str) or not email_value.strip():
                raise HTTPException(status_code=403, detail="A verified email is required")
            email = email_value.strip().lower()
            if auth_user.get("email_verified") is not True:
                raise HTTPException(status_code=403, detail="Email verification is required")
            if auth_user.get("banned") is True:
                raise HTTPException(status_code=403, detail="Account access is disabled")
            if email not in allowed_emails and not settings.open_registration:
                raise HTTPException(status_code=403, detail="This account is not approved for Atlas")

            principal = provision_verified_identity(
                session,
                identity_provider=IDENTITY_PROVIDER,
                subject=str(subject),
                email=email,
                display_name=(
                    name_value.strip()
                    if isinstance(name_value, str) and name_value.strip()
                    else None
                ),
            )
            session.commit()
    except HTTPException:
        raise
    except IdentityAccessDenied as exc:
        raise HTTPException(status_code=403, detail="Account access is disabled") from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503,
            detail={"status": "not_ready", "dependency": "identity_store"},
        ) from exc

    request.state.atlas_principal = principal
    return principal

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, Header, HTTPException, status
from supabase_auth.errors import AuthApiError, AuthError

logger = logging.getLogger(__name__)

_INVALID_TOKEN_CODES = {
    "bad_jwt",
    "invalid_jwt",
    "no_authorization",
    "user_not_found",
}


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    user_id: UUID


class AccessTokenVerifier(Protocol):
    def verify(self, access_token: str) -> UUID:
        """Return the user UUID only when the access token is verified."""


class SupabaseAuthApi(Protocol):
    def get_user(self, jwt: str | None = None) -> Any:
        """Resolve a user from a Supabase Auth access token."""


class InvalidAccessToken(Exception):
    pass


class AuthVerificationUnavailable(Exception):
    pass


class SupabaseAuthTokenVerifier:
    """Delegate access-token verification to the configured Supabase Auth service."""

    def __init__(self, auth_api: SupabaseAuthApi) -> None:
        self.auth_api = auth_api

    def verify(self, access_token: str) -> UUID:
        try:
            response = self.auth_api.get_user(access_token)
        except AuthApiError as exc:
            if exc.status in {400, 401, 403, 404} or exc.code in _INVALID_TOKEN_CODES:
                raise InvalidAccessToken from None
            logger.warning(
                "supabase_auth verification failed error_type=%s",
                type(exc).__name__,
            )
            raise AuthVerificationUnavailable from None
        except AuthError as exc:
            logger.warning(
                "supabase_auth verification failed error_type=%s",
                type(exc).__name__,
            )
            raise AuthVerificationUnavailable from None
        except Exception as exc:
            logger.warning(
                "supabase_auth verification failed error_type=%s",
                type(exc).__name__,
            )
            raise AuthVerificationUnavailable from None

        user = getattr(response, "user", None)
        subject = getattr(user, "id", None)
        try:
            return UUID(str(subject))
        except (AttributeError, TypeError, ValueError):
            raise InvalidAccessToken from None


def get_access_token_verifier() -> AccessTokenVerifier:
    from app.db.session import supabase_client

    return SupabaseAuthTokenVerifier(supabase_client.auth)


def _raise_auth_error(
    *,
    code: str,
    message: str,
    status_code: int = status.HTTP_401_UNAUTHORIZED,
) -> None:
    headers = {"WWW-Authenticate": "Bearer"} if status_code == status.HTTP_401_UNAUTHORIZED else None
    raise HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
        headers=headers,
    )


def authenticate_bearer_header(
    authorization: str | None,
    verifier: AccessTokenVerifier,
) -> AuthenticatedPrincipal:
    if authorization is None:
        _raise_auth_error(code="authentication_required", message="Bearer authentication is required.")

    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        _raise_auth_error(
            code="invalid_authorization_header",
            message="A valid Bearer authorization header is required.",
        )

    try:
        user_id = verifier.verify(parts[1])
    except InvalidAccessToken:
        _raise_auth_error(code="invalid_access_token", message="The access token is invalid or expired.")
    except AuthVerificationUnavailable:
        _raise_auth_error(
            code="authentication_service_unavailable",
            message="Authentication could not be verified right now.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if not isinstance(user_id, UUID):
        _raise_auth_error(code="invalid_access_token", message="The access token is invalid or expired.")
    return AuthenticatedPrincipal(user_id=user_id)


def get_authenticated_principal(
    authorization: str | None = Header(default=None, alias="Authorization"),
    verifier: AccessTokenVerifier = Depends(get_access_token_verifier),
) -> AuthenticatedPrincipal:
    return authenticate_bearer_header(authorization, verifier)

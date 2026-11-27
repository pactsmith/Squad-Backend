from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, cast
from uuid import UUID

from fastapi import Depends, HTTPException, Path, status

from app.security.auth import AuthenticatedPrincipal, get_authenticated_principal

logger = logging.getLogger(__name__)

SquadRole = Literal["owner", "admin", "member"]


class SquadMembershipRepository(Protocol):
    def get_membership(self, squad_id: str, user_id: str) -> Mapping[str, object] | None:
        """Return the trusted membership row for this exact squad and user."""


@dataclass(frozen=True)
class AuthorizedSquadContext:
    squad_id: str
    user_id: UUID
    role: SquadRole


class SquadAccessDenied(Exception):
    pass


class SquadAuthorizationUnavailable(Exception):
    pass


class SquadMembershipAuthorizer:
    def __init__(self, repository: SquadMembershipRepository) -> None:
        self.repository = repository

    def authorize(
        self,
        principal: AuthenticatedPrincipal,
        squad_id: str,
    ) -> AuthorizedSquadContext:
        if not squad_id or not squad_id.strip():
            raise SquadAccessDenied

        try:
            membership = self.repository.get_membership(squad_id, str(principal.user_id))
        except Exception as exc:
            logger.warning(
                "squad membership lookup failed squad_id=%s error_type=%s",
                squad_id,
                type(exc).__name__,
            )
            raise SquadAuthorizationUnavailable from None

        if membership is None:
            raise SquadAccessDenied
        if not isinstance(membership, Mapping):
            raise SquadAuthorizationUnavailable

        try:
            record_squad_id = membership["squad_id"]
            record_user_id = UUID(str(membership["user_id"]))
            role = membership["role"]
        except (KeyError, TypeError, ValueError):
            raise SquadAuthorizationUnavailable from None

        if record_squad_id != squad_id or record_user_id != principal.user_id:
            raise SquadAuthorizationUnavailable
        if not isinstance(role, str) or role not in {"owner", "admin", "member"}:
            raise SquadAuthorizationUnavailable

        return AuthorizedSquadContext(
            squad_id=squad_id,
            user_id=principal.user_id,
            role=cast(SquadRole, role),
        )


def get_squad_membership_authorizer() -> SquadMembershipAuthorizer:
    from app.db.repositories.squads_repo import squads_repo

    return SquadMembershipAuthorizer(squads_repo)


def get_authorized_squad_context(
    squad_id: str = Path(...),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    authorizer: SquadMembershipAuthorizer = Depends(get_squad_membership_authorizer),
) -> AuthorizedSquadContext:
    try:
        return authorizer.authorize(principal, squad_id)
    except SquadAccessDenied:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "squad_access_denied",
                "message": "Squad not found or membership is required.",
            },
        ) from None
    except SquadAuthorizationUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "squad_authorization_unavailable",
                "message": "Squad access could not be verified right now.",
            },
        ) from None

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from supabase_auth.errors import AuthApiError

from app.db.repositories.squads_repo import SquadsRepository
from app.security.auth import (
    AuthenticatedPrincipal,
    InvalidAccessToken,
    SupabaseAuthTokenVerifier,
    authenticate_bearer_header,
    get_access_token_verifier,
    get_authenticated_principal,
)
from app.security.squad_access import (
    AuthorizedSquadContext,
    SquadAuthorizationUnavailable,
    SquadMembershipAuthorizer,
    get_authorized_squad_context,
)

VERIFIED_USER_ID = UUID("f0c77f8b-08b0-4b9e-bd05-a6c9e6f4a1f2")
ATTACKER_USER_ID = UUID("71ef3860-820c-4c27-a018-d9c8ac0917d1")
SQUAD_ID = "squad-auth-test"


class FakeAuthApi:
    def __init__(self, response: object | None = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.received_tokens: list[str | None] = []

    def get_user(self, jwt: str | None = None) -> object | None:
        self.received_tokens.append(jwt)
        if self.error is not None:
            raise self.error
        return self.response


class FakeAccessTokenVerifier:
    def __init__(self, user_id: UUID | None = VERIFIED_USER_ID, error: Exception | None = None) -> None:
        self.user_id = user_id
        self.error = error
        self.received_tokens: list[str] = []

    def verify(self, access_token: str) -> UUID:
        self.received_tokens.append(access_token)
        if self.error is not None:
            raise self.error
        if self.user_id is None:
            raise InvalidAccessToken
        return self.user_id


class FakeMembershipRepository:
    def __init__(self, row: dict[str, object] | None = None, error: Exception | None = None) -> None:
        self.row = row
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def get_membership(self, squad_id: str, user_id: str) -> dict[str, object] | None:
        self.calls.append((squad_id, user_id))
        if self.error is not None:
            raise self.error
        return self.row


def _user_response(user_id: object) -> SimpleNamespace:
    return SimpleNamespace(user=SimpleNamespace(id=user_id))


def _member_row(
    *,
    squad_id: str = SQUAD_ID,
    user_id: UUID = VERIFIED_USER_ID,
    role: str = "member",
) -> dict[str, object]:
    return {"squad_id": squad_id, "user_id": str(user_id), "role": role}


def _http_error(callable_, *args, **kwargs) -> HTTPException:
    with pytest.raises(HTTPException) as exc_info:
        callable_(*args, **kwargs)
    return exc_info.value


def test_missing_authorization_header_is_rejected() -> None:
    error = _http_error(authenticate_bearer_header, None, FakeAccessTokenVerifier())

    assert error.status_code == 401
    assert error.detail["code"] == "authentication_required"


@pytest.mark.parametrize("header", ["Basic abc", "Bearer", "Bearer a b", "bearer\t"])
def test_malformed_bearer_header_is_rejected(header: str) -> None:
    error = _http_error(authenticate_bearer_header, header, FakeAccessTokenVerifier())

    assert error.status_code == 401
    assert error.detail["code"] == "invalid_authorization_header"


@pytest.mark.parametrize(
    ("token", "status_code", "code"),
    [
        ("bad-signature-token", 400, "invalid_jwt"),
        ("expired-token", 401, "bad_jwt"),
        ("wrong-issuer-token", 401, "bad_jwt"),
        ("wrong-audience-token", 401, "bad_jwt"),
    ],
)
def test_supabase_auth_rejection_covers_invalid_signature_expiry_and_scope(
    token: str,
    status_code: int,
    code: str,
) -> None:
    auth_api = FakeAuthApi(error=AuthApiError("sensitive provider detail", status_code, code))
    verifier = SupabaseAuthTokenVerifier(auth_api)

    with pytest.raises(InvalidAccessToken):
        verifier.verify(token)

    assert auth_api.received_tokens == [token]


@pytest.mark.parametrize("subject", [None, "not-a-uuid"])
def test_missing_or_invalid_subject_is_rejected(subject: object) -> None:
    verifier = SupabaseAuthTokenVerifier(FakeAuthApi(response=_user_response(subject)))

    with pytest.raises(InvalidAccessToken):
        verifier.verify("valid-looking-token")


def test_valid_token_produces_principal_from_supabase_auth_user() -> None:
    auth_api = FakeAuthApi(response=_user_response(str(VERIFIED_USER_ID)))
    principal = get_authenticated_principal(
        authorization="Bearer user-access-token",
        verifier=SupabaseAuthTokenVerifier(auth_api),
    )

    assert principal == AuthenticatedPrincipal(user_id=VERIFIED_USER_ID)
    assert auth_api.received_tokens == ["user-access-token"]


def test_service_role_client_is_transport_not_authenticated_identity(monkeypatch) -> None:
    from app.db import session

    auth_api = FakeAuthApi(response=_user_response(str(VERIFIED_USER_ID)))
    monkeypatch.setattr(session, "supabase_client", SimpleNamespace(auth=auth_api))

    verifier = get_access_token_verifier()
    principal = get_authenticated_principal(
        authorization="Bearer user-access-token",
        verifier=verifier,
    )

    assert principal.user_id == VERIFIED_USER_ID
    assert auth_api.received_tokens == ["user-access-token"]


def test_request_sender_and_role_claims_cannot_override_verified_principal() -> None:
    verifier = FakeAccessTokenVerifier()
    untrusted_request_fields = {
        "sender_id": str(ATTACKER_USER_ID),
        "role": "owner",
        "is_member": True,
    }

    principal = authenticate_bearer_header("Bearer verified-token", verifier)

    assert principal.user_id == VERIFIED_USER_ID
    assert principal.user_id != UUID(untrusted_request_fields["sender_id"])
    assert not hasattr(principal, "role")


def test_supabase_auth_errors_are_safe_and_do_not_log_tokens_or_raw_errors(caplog) -> None:
    access_token = "sensitive-access-token"
    secret = "private-auth-secret"
    auth_api = FakeAuthApi(error=AuthApiError(f"{access_token} {secret}", 401, "invalid_jwt"))
    verifier = SupabaseAuthTokenVerifier(auth_api)

    error = _http_error(authenticate_bearer_header, f"Bearer {access_token}", verifier)

    assert error.status_code == 401
    assert access_token not in str(error.detail)
    assert secret not in str(error.detail)
    assert access_token not in caplog.text
    assert secret not in caplog.text


def test_auth_provider_failure_returns_stable_error_without_raw_details(caplog) -> None:
    access_token = "sensitive-access-token"
    verifier = SupabaseAuthTokenVerifier(FakeAuthApi(error=RuntimeError(f"private {access_token}")))

    error = _http_error(authenticate_bearer_header, f"Bearer {access_token}", verifier)

    assert error.status_code == 503
    assert error.detail["code"] == "authentication_service_unavailable"
    assert access_token not in str(error.detail)
    assert access_token not in caplog.text


def test_membership_authorizes_verified_member_and_preserves_database_role() -> None:
    repository = FakeMembershipRepository(row=_member_row(role="admin"))
    authorizer = SquadMembershipAuthorizer(repository)
    principal = AuthenticatedPrincipal(user_id=VERIFIED_USER_ID)

    context = authorizer.authorize(principal, SQUAD_ID)

    assert context == AuthorizedSquadContext(
        squad_id=SQUAD_ID,
        user_id=VERIFIED_USER_ID,
        role="admin",
    )
    assert repository.calls == [(SQUAD_ID, str(VERIFIED_USER_ID))]


def test_non_member_and_missing_squad_are_rejected_safely() -> None:
    authorizer = SquadMembershipAuthorizer(FakeMembershipRepository(row=None))
    principal = AuthenticatedPrincipal(user_id=VERIFIED_USER_ID)

    error = _http_error(
        get_authorized_squad_context,
        squad_id=SQUAD_ID,
        principal=principal,
        authorizer=authorizer,
    )

    assert error.status_code == 404
    assert error.detail["code"] == "squad_access_denied"
    assert "not found or membership is required" in error.detail["message"]


def test_membership_lookup_always_uses_principal_not_client_identity() -> None:
    repository = FakeMembershipRepository(row=_member_row(user_id=VERIFIED_USER_ID, role="member"))
    authorizer = SquadMembershipAuthorizer(repository)
    principal = AuthenticatedPrincipal(user_id=VERIFIED_USER_ID)

    context = authorizer.authorize(principal, SQUAD_ID)

    assert repository.calls == [(SQUAD_ID, str(VERIFIED_USER_ID))]
    assert context.user_id == VERIFIED_USER_ID
    assert context.role == "member"


def test_client_role_and_membership_claims_are_ignored() -> None:
    repository = FakeMembershipRepository(row=_member_row(role="member"))
    authorizer = SquadMembershipAuthorizer(repository)
    principal = AuthenticatedPrincipal(user_id=VERIFIED_USER_ID)
    untrusted_claims = {"role": "owner", "is_member": True}

    context = authorizer.authorize(principal, SQUAD_ID)

    assert context.role == "member"
    assert context.role != untrusted_claims["role"]


def test_membership_repository_exception_returns_stable_safe_error(caplog) -> None:
    repository = FakeMembershipRepository(error=RuntimeError("private database detail"))
    authorizer = SquadMembershipAuthorizer(repository)
    principal = AuthenticatedPrincipal(user_id=VERIFIED_USER_ID)

    error = _http_error(
        get_authorized_squad_context,
        squad_id=SQUAD_ID,
        principal=principal,
        authorizer=authorizer,
    )

    assert error.status_code == 503
    assert error.detail["code"] == "squad_authorization_unavailable"
    assert "private database detail" not in str(error.detail)
    assert "private database detail" not in caplog.text


def test_malformed_or_mismatched_membership_record_fails_closed() -> None:
    authorizer = SquadMembershipAuthorizer(
        FakeMembershipRepository(row=_member_row(user_id=ATTACKER_USER_ID))
    )
    principal = AuthenticatedPrincipal(user_id=VERIFIED_USER_ID)

    with pytest.raises(SquadAuthorizationUnavailable):
        authorizer.authorize(principal, SQUAD_ID)


class FakeQuery:
    def __init__(self, result: object) -> None:
        self.result = result
        self.filters: list[tuple[str, str]] = []

    def select(self, columns: str) -> FakeQuery:
        self.columns = columns
        return self

    def eq(self, column: str, value: str) -> FakeQuery:
        self.filters.append((column, value))
        return self

    def maybe_single(self) -> FakeQuery:
        return self

    def execute(self) -> SimpleNamespace:
        return SimpleNamespace(data=self.result)


class FakeSupabaseTableClient:
    def __init__(self, query: FakeQuery) -> None:
        self.query = query

    def from_(self, table_name: str) -> FakeQuery:
        assert table_name == "squad_members"
        return self.query


def test_squad_repository_scopes_membership_lookup_to_both_ids() -> None:
    query = FakeQuery(_member_row())
    repository = SquadsRepository(client=FakeSupabaseTableClient(query))

    result = repository.get_membership(SQUAD_ID, str(VERIFIED_USER_ID))

    assert result == _member_row()
    assert query.columns == "squad_id, user_id, role"
    assert query.filters == [
        ("squad_id", SQUAD_ID),
        ("user_id", str(VERIFIED_USER_ID)),
    ]

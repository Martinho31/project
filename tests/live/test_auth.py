"""dispatch.live.auth — verifying a Supabase Auth JWT and resolving its
organization_id via the profiles table (Task 12's raw-SQL table, not an
ORM model — see that task for why)."""
from unittest.mock import patch

import jwt
import pytest

from dispatch.live.auth import resolve_organization_id, verify_supabase_jwt


def test_verify_supabase_jwt_returns_the_sub_claim_for_a_valid_token():
    with patch("dispatch.live.auth.settings") as mock_settings:
        mock_settings.supabase_jwt_secret = "test-secret"
        token = jwt.encode({"sub": "user-123", "aud": "authenticated"}, "test-secret", algorithm="HS256")

        user_id = verify_supabase_jwt(token)

    assert user_id == "user-123"


def test_verify_supabase_jwt_raises_for_a_token_signed_with_the_wrong_secret():
    with patch("dispatch.live.auth.settings") as mock_settings:
        mock_settings.supabase_jwt_secret = "test-secret"
        token = jwt.encode({"sub": "user-123", "aud": "authenticated"}, "wrong-secret", algorithm="HS256")

        with pytest.raises(jwt.InvalidTokenError):
            verify_supabase_jwt(token)


def test_resolve_organization_id_queries_the_profiles_table(sqlite_session, org_id):
    from sqlalchemy import text
    sqlite_session.execute(text(
        "CREATE TABLE profiles (id TEXT PRIMARY KEY, organization_id INTEGER NOT NULL)"
    ))
    sqlite_session.execute(
        text("INSERT INTO profiles (id, organization_id) VALUES (:id, :org_id)"),
        {"id": "user-123", "org_id": org_id},
    )
    sqlite_session.commit()

    assert resolve_organization_id(sqlite_session, "user-123") == org_id


def test_resolve_organization_id_returns_none_for_an_unknown_user(sqlite_session, org_id):
    from sqlalchemy import text
    sqlite_session.execute(text(
        "CREATE TABLE profiles (id TEXT PRIMARY KEY, organization_id INTEGER NOT NULL)"
    ))
    sqlite_session.commit()

    assert resolve_organization_id(sqlite_session, "unknown-user") is None

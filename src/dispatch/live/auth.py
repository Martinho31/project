"""Verifying the Supabase Auth JWT a Next.js Server Action forwards to
api/dispatch_override.py, and resolving the caller's organization_id.
profiles is Task 12's raw SQL table, not an ORM model (see that task) —
queried here with SQLAlchemy Core text(), not the ORM."""
import jwt
from sqlalchemy import text
from sqlalchemy.orm import Session

from dispatch.config import settings


def verify_supabase_jwt(token: str) -> str:
    """Returns the verified token's `sub` claim (the Supabase Auth user id).
    Raises jwt.InvalidTokenError (or a subclass) if the token is invalid,
    expired, or signed with the wrong secret."""
    payload = jwt.decode(token, settings.supabase_jwt_secret, algorithms=["HS256"], audience="authenticated")
    return payload["sub"]


def resolve_organization_id(session: Session, user_id: str) -> int | None:
    row = session.execute(
        text("SELECT organization_id FROM profiles WHERE id = :user_id"), {"user_id": user_id}
    ).one_or_none()
    return row[0] if row is not None else None

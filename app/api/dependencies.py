from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import UserProfile
from app.providers.supabase_auth import AuthProviderError, supabase_auth


def current_profile(
    authorization: Annotated[str | None, Header()] = None,
    db: Session = Depends(get_db),
) -> UserProfile:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer access token required")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Bearer access token required")

    try:
        auth_user = __import__("asyncio").run(supabase_auth.get_user(token))
    except AuthProviderError as error:
        raise HTTPException(status_code=401, detail="Invalid or expired access token") from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail="Authentication unavailable") from error

    user_id = auth_user.get("id")
    email = auth_user.get("email")
    if not user_id or not email:
        raise HTTPException(status_code=401, detail="Authentication user data is incomplete")

    profile = db.get(UserProfile, user_id)
    if profile is None:
        metadata = auth_user.get("user_metadata") or {}
        profile = UserProfile(
            id=user_id,
            email=email,
            first_name=(metadata.get("first_name") or "User")[:80],
            last_name=(metadata.get("last_name") or "Account")[:80],
            email_verified=bool(auth_user.get("email_confirmed_at")),
        )
        db.add(profile)
        db.commit()
        db.refresh(profile)
    else:
        profile.email = email
        profile.email_verified = bool(auth_user.get("email_confirmed_at"))
        db.commit()
    return profile

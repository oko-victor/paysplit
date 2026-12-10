from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import UserProfile
from app.providers.supabase_auth import AuthProviderError, supabase_auth
from app.services.audit import record_audit_event

router = APIRouter(prefix="/auth", tags=["authentication"])


class RegisterRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class EmailRequest(BaseModel):
    email: EmailStr


class VerifyEmailRequest(BaseModel):
    token_hash: str = Field(min_length=10, max_length=2048)


class PasswordUpdateRequest(BaseModel):
    new_password: str = Field(min_length=10, max_length=128)


def _provider_call_error(error: AuthProviderError):
    # Provider errors are mapped without exposing raw response bodies.
    status = error.status_code if 400 <= error.status_code < 500 else 502
    raise HTTPException(status_code=status, detail=error.message)


def _record_auth_event(
    db: Session,
    action: str,
    *,
    user_data: dict | None = None,
    fallback_email: str | None = None,
    first_name: str = "User",
    last_name: str = "Account",
) -> None:
    """Record an authentication event without storing credentials, tokens or email addresses."""
    user_data = user_data or {}
    user_id = user_data.get("id")
    email = user_data.get("email") or fallback_email
    profile = db.get(UserProfile, user_id) if user_id else None

    if user_id and email and profile is None:
        profile = UserProfile(
            id=user_id,
            email=email,
            first_name=first_name[:80],
            last_name=last_name[:80],
            email_verified=bool(user_data.get("email_confirmed_at")),
        )
        db.add(profile)
        db.flush()
    elif profile is not None and email:
        profile.email = email
        if user_data.get("email_confirmed_at"):
            profile.email_verified = True

    # Avoid writing a dangling foreign key if the auth provider did not return
    # enough information to associate the event with a local profile.
    if profile is None:
        user_id = None

    record_audit_event(
        db,
        user_id=user_id,
        action=action,
        entity_type="authentication",
        entity_id=user_id,
        actor_type="user" if user_id else "anonymous",
    )
    db.commit()


@router.post("/register", status_code=202)
async def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    try:
        result = await supabase_auth.sign_up(
            payload.email, payload.password, payload.first_name, payload.last_name
        )
        user = result.get("user") or {}
        _record_auth_event(
            db,
            "auth.registered",
            user_data=user,
            fallback_email=payload.email,
            first_name=payload.first_name,
            last_name=payload.last_name,
        )
        # Do not echo password, tokens or identity payloads.
        return {
            "message": "If registration is accepted, check your email to verify the account.",
            "user_id": user.get("id"),
            "email_confirmation_required": True,
        }
    except AuthProviderError as error:
        _provider_call_error(error)


@router.post("/login")
async def login(payload: LoginRequest, db: Session = Depends(get_db)):
    try:
        result = await supabase_auth.sign_in(payload.email, payload.password)
        user = result.get("user") or {}
        _record_auth_event(db, "auth.login_succeeded", user_data=user)
        return {
            "access_token": result.get("access_token"),
            "refresh_token": result.get("refresh_token"),
            "token_type": result.get("token_type", "bearer"),
            "expires_in": result.get("expires_in"),
            "user": user,
        }
    except AuthProviderError as error:
        _provider_call_error(error)


@router.post("/verify-email")
async def verify_email(payload: VerifyEmailRequest, db: Session = Depends(get_db)):
    try:
        result = await supabase_auth.verify_email(payload.token_hash)
        user = result.get("user") or {}
        _record_auth_event(db, "auth.email_verified", user_data=user)
        return {
            "message": "Email verification response received.",
            "access_token": result.get("access_token"),
            "refresh_token": result.get("refresh_token"),
            "user": user,
        }
    except AuthProviderError as error:
        _provider_call_error(error)


@router.post("/password-reset", status_code=202)
async def password_reset(payload: EmailRequest, db: Session = Depends(get_db)):
    try:
        await supabase_auth.request_password_reset(payload.email)
        # Do not attach the event to an account or store the submitted email:
        # the endpoint intentionally does not reveal whether an account exists.
        _record_auth_event(db, "auth.password_reset_requested")
        return {"message": "If the account exists, password reset instructions have been sent."}
    except AuthProviderError as error:
        _provider_call_error(error)


@router.put("/password")
async def update_password(
    payload: PasswordUpdateRequest,
    authorization: Annotated[str | None, Header()] = None,
    db: Session = Depends(get_db),
):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer access token required")
    token = authorization.split(" ", 1)[1].strip()
    try:
        result = await supabase_auth.update_password(token, payload.new_password)
        _record_auth_event(db, "auth.password_updated", user_data=result)
        return {"message": "Password updated.", "user_id": result.get("id")}
    except AuthProviderError as error:
        _provider_call_error(error)


@router.get("/me")
async def current_user(authorization: Annotated[str | None, Header()] = None):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer access token required")
    token = authorization.split(" ", 1)[1].strip()
    try:
        user = await supabase_auth.get_user(token)
        return {"user": user}
    except AuthProviderError as error:
        _provider_call_error(error)

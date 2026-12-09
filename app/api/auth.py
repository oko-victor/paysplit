from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field

from app.providers.supabase_auth import AuthProviderError, supabase_auth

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


@router.post("/register", status_code=202)
async def register(payload: RegisterRequest):
    try:
        result = await supabase_auth.sign_up(
            payload.email, payload.password, payload.first_name, payload.last_name
        )
        # Do not echo password, tokens or identity payloads.
        user = result.get("user") or {}
        return {"message": "If registration is accepted, check your email to verify the account.",
                "user_id": user.get("id"), "email_confirmation_required": True}
    except AuthProviderError as error:
        _provider_call_error(error)


@router.post("/login")
async def login(payload: LoginRequest):
    try:
        result = await supabase_auth.sign_in(payload.email, payload.password)
        return {
            "access_token": result.get("access_token"),
            "refresh_token": result.get("refresh_token"),
            "token_type": result.get("token_type", "bearer"),
            "expires_in": result.get("expires_in"),
            "user": result.get("user"),
        }
    except AuthProviderError as error:
        _provider_call_error(error)


@router.post("/verify-email")
async def verify_email(payload: VerifyEmailRequest):
    try:
        result = await supabase_auth.verify_email(payload.token_hash)
        return {
            "message": "Email verification response received.",
            "access_token": result.get("access_token"),
            "refresh_token": result.get("refresh_token"),
            "user": result.get("user"),
        }
    except AuthProviderError as error:
        _provider_call_error(error)


@router.post("/password-reset", status_code=202)
async def password_reset(payload: EmailRequest):
    try:
        await supabase_auth.request_password_reset(payload.email)
        return {"message": "If the account exists, password reset instructions have been sent."}
    except AuthProviderError as error:
        _provider_call_error(error)


@router.put("/password")
async def update_password(
    payload: PasswordUpdateRequest,
    authorization: Annotated[str | None, Header()] = None,
):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer access token required")
    token = authorization.split(" ", 1)[1].strip()
    try:
        result = await supabase_auth.update_password(token, payload.new_password)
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

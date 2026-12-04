"""Authenticated opt-in MFA management. Password + factor required for removal."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.auth import issue_login_token
from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models.user import User
from backend.app.models.user_mfa import UserMfa
from backend.app.security.auth import get_current_user, revoke_user_refresh_tokens, verify_password
from backend.app.security import mfa
from backend.app.security.ratelimit import rate_limiter
from backend.app.services import audit_log

router = APIRouter(prefix="/auth/mfa", tags=["Authenticator security"])


class PasswordProof(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)


class FactorProof(PasswordProof):
    code: str = Field(min_length=1, max_length=64)


def _password(db, user, password):
    if not rate_limiter.allow("mfa-manage", user.id, 10, 300):
        raise HTTPException(429, "Too many security-setting attempts. Try again later.")
    original_version = user.token_version
    # Serialize factor changes with password/session changes; refresh the identity
    # map under the lock so stale requests cannot overwrite a newer version.
    db.query(User).filter(User.id == user.id).populate_existing().with_for_update().one()
    if user.token_version != original_version:
        raise HTTPException(401, "Session expired. Sign in again.")
    if not verify_password(password, user.password_hash):
        raise HTTPException(401, "Current password is incorrect.")


def _replace_sessions(db, user, request, response, action):
    # The factor state change invalidates all pre-change access/refresh sessions.
    user.token_version += 1
    revoke_user_refresh_tokens(db, user.id)
    return issue_login_token(request, action, user, db, response)


@router.get("")
def status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.get(UserMfa, user.id)
    return {"enabled": bool(row and row.enabled), "enrollment_available": bool(settings.MFA_ENCRYPTION_KEY),
            "recovery_codes_remaining": len(row.recovery_hashes or []) if row and row.enabled else 0}


@router.post("/begin")
def begin(body: PasswordProof, request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _password(db, user, body.current_password)
    result = mfa.begin_enrollment(db, user)
    audit_log.record("mfa_enrollment_started", request=request, principal=user)
    return result


@router.post("/confirm")
def confirm(body: FactorProof, request: Request, response: Response,
            user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _password(db, user, body.current_password)
    codes = mfa.confirm_enrollment(db, user.id, body.code)
    session = _replace_sessions(db, user, request, response, "mfa_enabled")
    return {"enabled": True, "recovery_codes": codes, "session": session}


@router.post("/disable")
def disable(body: FactorProof, request: Request, response: Response,
            user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _password(db, user, body.current_password)
    row = db.get(UserMfa, user.id)
    if row is None or not row.enabled:
        raise HTTPException(409, "Authenticator is not enabled.")
    mfa.require_factor(db, user.id, body.code, commit=False)
    row = db.query(UserMfa).filter(UserMfa.user_id == user.id).with_for_update().one()
    db.delete(row)
    session = _replace_sessions(db, user, request, response, "mfa_disabled")
    return {"enabled": False, "session": session}

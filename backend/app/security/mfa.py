"""TOTP (RFC 6238/SHA-1/6 digits/30 s) with encrypted seeds and replay protection."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.user_mfa import UserMfa
from backend.app.models.user import User
from backend.app.security.ratelimit import rate_limiter

MFA_REQUIRED = "Authenticator or recovery code required."
MFA_INVALID = "Authenticator or recovery code is invalid."


def _counter_now():
    return int(time.time()) // 30


def _cipher():
    try:
        return Fernet(settings.MFA_ENCRYPTION_KEY.encode("ascii"))
    except (ValueError, UnicodeError):
        raise HTTPException(503, "Authenticator enrollment is unavailable. Contact your administrator.") from None


def _decrypt(ciphertext):
    try:
        return _cipher().decrypt(ciphertext.encode("ascii")).decode("ascii")
    except (InvalidToken, ValueError, AttributeError):
        raise HTTPException(503, "Authenticator verification is unavailable. Contact your administrator.") from None


def totp(secret: str, counter: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff
    return f"{number % 1000000:06d}"


def _matching_counter(secret: str, code: str):
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    counter = _counter_now()
    matches = [n for n in range(max(0, counter - 1), counter + 2) if hmac.compare_digest(totp(secret, n), code)]
    return max(matches) if matches else None


def _recovery_hash(code: str):
    return hashlib.sha256(code.strip().lower().encode("ascii", errors="replace")).hexdigest()


def _locked(db: Session, user_id: str):
    return db.query(UserMfa).filter(UserMfa.user_id == user_id).with_for_update().first()


def require_factor(db: Session, user_id: str, code: str | None, *, commit=False, expected_token_version=None):
    # Enrollment/removal and sign-in use the same lock order: principal, factor.
    # Keep these locks until the caller commits factor consumption and BOTH tokens.
    user = db.query(User).filter(User.id == user_id).populate_existing().with_for_update().first()
    if user is None or (expected_token_version is not None and user.token_version != expected_token_version):
        db.rollback()
        raise HTTPException(401, "Sign-in state changed. Please try again.")
    row = _locked(db, user_id)
    if row is None or not row.enabled:
        if commit:
            db.commit()
        return
    if not code:
        db.rollback()
        raise HTTPException(401, MFA_REQUIRED)
    if not rate_limiter.allow("mfa-verify", user_id, 5, 300):
        db.rollback()
        raise HTTPException(429, "Too many authenticator attempts. Try again later.")
    counter = _matching_counter(_decrypt(row.secret_ciphertext), code.strip())
    if counter is not None and counter > row.last_counter:
        row.last_counter = counter
        if commit:
            db.commit()
        return
    candidate = _recovery_hash(code)
    hashes = list(row.recovery_hashes or [])
    used = next((entry for entry in hashes if hmac.compare_digest(entry, candidate)), None)
    if used:
        row.recovery_hashes = [entry for entry in hashes if entry != used]
        if commit:
            db.commit()
        return
    db.rollback()
    raise HTTPException(401, MFA_INVALID)


def begin_enrollment(db: Session, user):
    cipher = _cipher()
    row = _locked(db, user.id)
    if row is not None and row.enabled:
        db.rollback()
        raise HTTPException(409, "Authenticator is already enabled.")
    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    if row is None:
        row = UserMfa(user_id=user.id)
        db.add(row)
    row.pending_ciphertext = cipher.encrypt(secret.encode("ascii")).decode("ascii")
    row.pending_expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=10)
    db.commit()
    uri = "otpauth://totp/" + quote("RevClyra:" + user.email, safe="") + "?" + urlencode({
        "secret": secret, "issuer": "RevClyra", "algorithm": "SHA1", "digits": "6", "period": "30"})
    return {"secret": secret, "otpauth_uri": uri, "expires_in": 600}


def confirm_enrollment(db: Session, user_id: str, code: str):
    if not rate_limiter.allow("mfa-enroll", user_id, 5, 300):
        raise HTTPException(429, "Too many authenticator attempts. Try again later.")
    row = _locked(db, user_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if row is None or row.enabled or not row.pending_expires_at or row.pending_expires_at <= now:
        db.rollback()
        raise HTTPException(400, "Authenticator setup expired or unavailable. Start setup again.")
    counter = _matching_counter(_decrypt(row.pending_ciphertext), code.strip())
    if counter is None:
        db.rollback()
        raise HTTPException(400, MFA_INVALID)
    codes = [secrets.token_hex(16) for _ in range(10)]
    row.enabled = True
    row.secret_ciphertext = row.pending_ciphertext
    row.pending_ciphertext = None
    row.pending_expires_at = None
    row.last_counter = counter
    row.recovery_hashes = [_recovery_hash(value) for value in codes]
    return codes

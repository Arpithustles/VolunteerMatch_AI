from datetime import datetime, timedelta
import hashlib
import hmac
import secrets
import smtplib

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.schemas.common import UserCreate, Token, LoginRequest, UserOut
from app.models import EmailOTPChallenge, User, UserRole, VolunteerProfile, Organization
from app.core.config import settings
from app.core.security import get_password_hash, verify_password, create_access_token
from app.core.deps import get_current_user
from app.services.email import send_email_otp

router = APIRouter(prefix="/auth", tags=["auth"])


class OTPEmailRequest(BaseModel):
    email: EmailStr


class OTPVerifyRequest(BaseModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")


def _otp_hash(email: str, code: str) -> str:
    value = f"{email}|{code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), value, hashlib.sha256).hexdigest()


@router.get("/otp/config")
def otp_config():
    return {
        "required": settings.EMAIL_OTP_REQUIRED,
        "enabled": bool(settings.SMTP_HOST and settings.SMTP_FROM_EMAIL),
    }


@router.post("/otp/request")
def request_otp(payload: OTPEmailRequest, db: Session = Depends(get_db)):
    if not settings.SMTP_HOST or not settings.SMTP_FROM_EMAIL:
        raise HTTPException(status_code=503, detail="Email verification is not configured")

    email = str(payload.email).lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Email already registered")

    latest = (
        db.query(EmailOTPChallenge)
        .filter(EmailOTPChallenge.email == email)
        .order_by(EmailOTPChallenge.created_at.desc())
        .first()
    )
    now = datetime.utcnow()
    if latest and now - latest.created_at < timedelta(seconds=60):
        raise HTTPException(status_code=429, detail="Please wait before requesting another code")

    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = EmailOTPChallenge(
        email=email,
        code_hash=_otp_hash(email, code),
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    db.add(challenge)
    db.commit()
    try:
        send_email_otp(email, code)
    except (OSError, RuntimeError, smtplib.SMTPException) as exc:
        db.delete(challenge)
        db.commit()
        raise HTTPException(status_code=502, detail="Could not send verification email") from exc
    db.query(EmailOTPChallenge).filter(
        EmailOTPChallenge.email == email,
        EmailOTPChallenge.id != challenge.id,
    ).delete()
    db.commit()
    return {"message": "Verification code sent"}


@router.post("/otp/verify")
def verify_otp(payload: OTPVerifyRequest, db: Session = Depends(get_db)):
    email = str(payload.email).lower()
    challenge = (
        db.query(EmailOTPChallenge)
        .filter(EmailOTPChallenge.email == email)
        .order_by(EmailOTPChallenge.created_at.desc())
        .first()
    )
    if not challenge or challenge.expires_at <= datetime.utcnow():
        raise HTTPException(status_code=400, detail="Verification code is invalid or expired")
    if challenge.verified:
        return {"verified": True}
    if challenge.attempts >= 5:
        raise HTTPException(status_code=429, detail="Too many incorrect codes; request a new one")

    challenge.attempts += 1
    if not hmac.compare_digest(challenge.code_hash, _otp_hash(email, payload.code)):
        db.commit()
        raise HTTPException(status_code=400, detail="Verification code is invalid or expired")
    challenge.verified = True
    db.commit()
    return {"verified": True}


@router.post("/register", response_model=Token)
def register(payload: UserCreate, db: Session = Depends(get_db)):
    email = str(payload.email).lower()
    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    if payload.role == UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="Admin registration not allowed")
    challenge = None
    if settings.EMAIL_OTP_REQUIRED:
        challenge = (
            db.query(EmailOTPChallenge)
            .filter(
                EmailOTPChallenge.email == email,
                EmailOTPChallenge.verified.is_(True),
                EmailOTPChallenge.expires_at > datetime.utcnow(),
            )
            .order_by(EmailOTPChallenge.created_at.desc())
            .first()
        )
        if not challenge:
            raise HTTPException(status_code=400, detail="Verify your email before registering")
    user = User(
        email=email,
        full_name=payload.full_name.strip(),
        hashed_password=get_password_hash(payload.password),
        role=UserRole(payload.role.value),
    )
    db.add(user)
    db.flush()
    if user.role == UserRole.VOLUNTEER:
        db.add(VolunteerProfile(user_id=user.id))
    elif user.role == UserRole.NGO:
        db.add(Organization(user_id=user.id, name=payload.full_name.strip() or "My Organization"))
    if challenge:
        db.query(EmailOTPChallenge).filter(EmailOTPChallenge.email == email).delete()
    db.commit()
    db.refresh(user)
    token = create_access_token(subject=user.id, role=user.role.value)
    return Token(access_token=token, role=user.role.value, user_id=user.id, full_name=user.full_name)

@router.post("/login", response_model=Token)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email.lower()).first()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account inactive")
    token = create_access_token(subject=user.id, role=user.role.value)
    return Token(access_token=token, role=user.role.value, user_id=user.id, full_name=user.full_name)

@router.get("/me", response_model=UserOut)
def me(current_user: User = Depends(get_current_user)):
    return current_user

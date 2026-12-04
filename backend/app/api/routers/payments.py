import hashlib
import hmac
import json
import logging
import uuid
from datetime import datetime

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import get_current_user, require_roles
from app.db.session import get_db
from app.models import Opportunity, Payment, User, UserRole

router = APIRouter(prefix="/payments", tags=["payments"])
logger = logging.getLogger(__name__)
RAZORPAY_API = "https://api.razorpay.com/v1"


class OrderRequest(BaseModel):
    amount_rupees: int = Field(ge=1, le=100_000)
    opportunity_id: int | None = None


class CheckoutVerification(BaseModel):
    order_id: str
    payment_id: str
    signature: str


def _gateway_enabled() -> bool:
    return bool(settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET)


@router.get("/config")
def payment_config():
    return {
        "enabled": _gateway_enabled(),
        "key_id": settings.RAZORPAY_KEY_ID if _gateway_enabled() else None,
    }


@router.post("/orders")
def create_order(
    payload: OrderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.VOLUNTEER)),
):
    if not _gateway_enabled():
        raise HTTPException(status_code=503, detail="Razorpay payments are not configured")

    if payload.opportunity_id is not None:
        opportunity = db.get(Opportunity, payload.opportunity_id)
        if not opportunity:
            raise HTTPException(status_code=404, detail="Opportunity not found")

    amount_paise = payload.amount_rupees * 100
    try:
        response = httpx.post(
            f"{RAZORPAY_API}/orders",
            auth=(settings.RAZORPAY_KEY_ID or "", settings.RAZORPAY_KEY_SECRET or ""),
            json={
                "amount": amount_paise,
                "currency": "INR",
                "receipt": f"vm-{uuid.uuid4().hex}",
                "notes": {
                    "user_id": str(current_user.id),
                    "opportunity_id": str(payload.opportunity_id or ""),
                },
            },
            timeout=10,
        )
        response.raise_for_status()
        provider_order = response.json()
    except (httpx.HTTPError, ValueError):
        logger.exception("Could not create Razorpay order")
        raise HTTPException(status_code=502, detail="Payment provider could not create an order")

    if not isinstance(provider_order, dict):
        logger.error("Razorpay returned an invalid order response")
        raise HTTPException(status_code=502, detail="Payment provider returned an invalid order")
    order_id = provider_order.get("id")
    if (
        not isinstance(order_id, str)
        or provider_order.get("amount") != amount_paise
        or provider_order.get("currency") != "INR"
    ):
        logger.error("Razorpay returned an invalid order response")
        raise HTTPException(status_code=502, detail="Payment provider returned an invalid order")

    payment = Payment(
        user_id=current_user.id,
        opportunity_id=payload.opportunity_id,
        provider_order_id=order_id,
        amount_paise=amount_paise,
    )
    db.add(payment)
    db.commit()
    return {
        "order_id": order_id,
        "amount": amount_paise,
        "currency": "INR",
        "key_id": settings.RAZORPAY_KEY_ID,
        "payment_id": payment.id,
    }


@router.post("/verify")
def verify_checkout(
    payload: CheckoutVerification,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not _gateway_enabled():
        raise HTTPException(status_code=503, detail="Razorpay payments are not configured")
    payment = (
        db.query(Payment)
        .filter(
            Payment.provider_order_id == payload.order_id,
            Payment.user_id == current_user.id,
        )
        .first()
    )
    if not payment:
        raise HTTPException(status_code=404, detail="Payment order not found")

    signed_data = f"{payload.order_id}|{payload.payment_id}".encode()
    expected_signature = hmac.new(
        (settings.RAZORPAY_KEY_SECRET or "").encode(), signed_data, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_signature, payload.signature):
        raise HTTPException(status_code=400, detail="Payment signature is invalid")

    try:
        response = httpx.get(
            f"{RAZORPAY_API}/payments/{payload.payment_id}",
            auth=(settings.RAZORPAY_KEY_ID or "", settings.RAZORPAY_KEY_SECRET or ""),
            timeout=10,
        )
        response.raise_for_status()
        provider_payment = response.json()
    except (httpx.HTTPError, ValueError):
        logger.exception("Could not confirm Razorpay payment")
        raise HTTPException(status_code=502, detail="Payment provider could not confirm the payment")

    if not isinstance(provider_payment, dict):
        logger.error("Razorpay returned an invalid payment response")
        raise HTTPException(status_code=502, detail="Payment provider returned an invalid payment")
    if (
        provider_payment.get("order_id") != payment.provider_order_id
        or provider_payment.get("amount") != payment.amount_paise
        or provider_payment.get("currency") != payment.currency
        or provider_payment.get("status") != "captured"
        or provider_payment.get("captured") is not True
    ):
        raise HTTPException(status_code=409, detail="Payment has not been captured")

    if payment.status == "paid" and payment.provider_payment_id != payload.payment_id:
        raise HTTPException(status_code=409, detail="This order has already been paid")
    if payment.status != "paid":
        payment.provider_payment_id = payload.payment_id
        payment.status = "paid"
        payment.paid_at = datetime.utcnow()
        db.commit()
    return {"status": payment.status}


@router.post("/webhook")
async def razorpay_webhook(
    request: Request,
    db: Session = Depends(get_db),
    signature: str | None = Header(default=None, alias="X-Razorpay-Signature"),
):
    if not settings.RAZORPAY_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Razorpay webhook is not configured")
    body = await request.body()
    expected_signature = hmac.new(
        settings.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256
    ).hexdigest()
    if not signature or not hmac.compare_digest(expected_signature, signature):
        raise HTTPException(status_code=400, detail="Webhook signature is invalid")
    try:
        event = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Webhook payload is invalid")
    if not isinstance(event, dict):
        raise HTTPException(status_code=400, detail="Webhook payload is invalid")

    if event.get("event") == "payment.captured":
        event_payload = event.get("payload")
        payment_payload = event_payload.get("payment") if isinstance(event_payload, dict) else None
        entity = payment_payload.get("entity") if isinstance(payment_payload, dict) else None
        if not isinstance(entity, dict):
            raise HTTPException(status_code=400, detail="Captured payment payload is invalid")
        order_id = entity.get("order_id")
        payment = db.query(Payment).filter(Payment.provider_order_id == order_id).first()
        if payment:
            if (
                entity.get("amount") != payment.amount_paise
                or entity.get("currency") != payment.currency
                or not entity.get("id")
            ):
                raise HTTPException(status_code=400, detail="Captured payment does not match the order")
            if payment.status == "paid" and payment.provider_payment_id != entity["id"]:
                raise HTTPException(status_code=409, detail="This order has already been paid")
            payment.provider_payment_id = entity["id"]
            payment.status = "paid"
            payment.paid_at = datetime.utcnow()
            db.commit()
    return {"received": True}

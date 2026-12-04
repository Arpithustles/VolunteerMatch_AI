import hashlib
import hmac
import json

from app.api.routers import payments
from app.core.config import settings
from tests.conftest import auth_headers


def test_email_otp_is_required_and_single_use(client, monkeypatch):
    sent_codes = []
    monkeypatch.setattr(settings, "EMAIL_OTP_REQUIRED", True)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "noreply@example.test")
    monkeypatch.setattr(    "app.api.routers.auth.send_email_otp", lambda email, code: sent_codes.append((email, code)))

    account = {
        "email": "new.volunteer@example.com",
        "full_name": "New Volunteer",
        "password": "secure123",
        "role": "volunteer",
    }
    assert client.post("/auth/register", json=account).status_code == 400

    requested = client.post("/auth/otp/request", json={"email": account["email"]})
    assert requested.status_code == 200
    assert sent_codes[0][0] == account["email"]

    wrong_code = "000000" if sent_codes[0][1] != "000000" else "000001"
    invalid = client.post("/auth/otp/verify", json={"email": account["email"], "code": wrong_code})
    assert invalid.status_code == 400
    verified = client.post(
        "/auth/otp/verify",
        json={"email": account["email"], "code": sent_codes[0][1]},
    )
    assert verified.status_code == 200

    registered = client.post("/auth/register", json=account)
    assert registered.status_code == 200
    unverified_account = {**account, "email": "new.volunteer2@example.com"}
    assert client.post("/auth/register", json=unverified_account).status_code == 400


def test_razorpay_order_verification_and_webhook(client, monkeypatch):
    monkeypatch.setattr(settings, "RAZORPAY_KEY_ID", "rzp_test_key")
    monkeypatch.setattr(settings, "RAZORPAY_KEY_SECRET", "test-secret")
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", "webhook-secret")
    headers = auth_headers(client, "volunteer@volunteermatch.ai", "Volunteer@123")

    class ProviderResponse:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self.data

    monkeypatch.setattr(
        payments.httpx,
        "post",
        lambda *args, **kwargs: ProviderResponse(
            {"id": "order_test_123", "amount": 25000, "currency": "INR"}
        ),
    )
    created = client.post(
        "/payments/orders",
        headers=headers,
        json={"amount_rupees": 250, "opportunity_id": None},
    )
    assert created.status_code == 200, created.text
    assert created.json()["order_id"] == "order_test_123"

    signature = hmac.new(
        b"test-secret",
        b"order_test_123|pay_test_123",
        hashlib.sha256,
    ).hexdigest()
    monkeypatch.setattr(
        payments.httpx,
        "get",
        lambda *args, **kwargs: ProviderResponse(
            {
                "order_id": "order_test_123",
                "amount": 25000,
                "currency": "INR",
                "status": "captured",
                "captured": True,
            }
        ),
    )
    verified = client.post(
        "/payments/verify",
        headers=headers,
        json={
            "order_id": "order_test_123",
            "payment_id": "pay_test_123",
            "signature": signature,
        },
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "paid"

    event = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_test_123",
                    "order_id": "order_test_123",
                    "amount": 25000,
                    "currency": "INR",
                }
            }
        },
    }
    body = json.dumps(event, separators=(",", ":")).encode()
    webhook_signature = hmac.new(b"webhook-secret", body, hashlib.sha256).hexdigest()
    webhook = client.post(
        "/payments/webhook",
        content=body,
        headers={"X-Razorpay-Signature": webhook_signature},
    )
    assert webhook.status_code == 200, webhook.text

from email.message import EmailMessage
import smtplib

from app.core.config import settings


def send_email_otp(recipient: str, code: str) -> None:
    if not settings.SMTP_HOST or not settings.SMTP_FROM_EMAIL:
        raise RuntimeError("Email OTP is enabled but SMTP_HOST and SMTP_FROM_EMAIL are not configured")

    message = EmailMessage()
    message["Subject"] = "Your VolunteerMatch AI verification code"
    message["From"] = settings.SMTP_FROM_EMAIL
    message["To"] = recipient
    message.set_content(
        f"Your VolunteerMatch AI verification code is {code}. "
        "It expires in 10 minutes. If you did not request this, you can ignore this email."
    )

    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as smtp:
        smtp.starttls()
        if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
            smtp.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        smtp.send_message(message)

from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

from app.shared_kernel.infrastructure.config import get_settings


class SmtpMailAdapter:
    """Delivers transactional emails to Mailpit SMTP (:1025)."""

    def send_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        html_body: str | None = None,
    ) -> dict[str, Any]:
        settings = get_settings()
        msg = EmailMessage()
        msg["From"] = settings.smtp_from
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(body_text)
        if html_body:
            msg.add_alternative(html_body, subtype="html")

        try:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=5) as smtp:
                smtp.send_message(msg)
            return {
                "delivered": True,
                "to": to_email,
                "subject": subject,
                "ui": settings.mailpit_ui_url,
            }
        except Exception as exc:
            return {"delivered": False, "to": to_email, "subject": subject, "error": str(exc)}

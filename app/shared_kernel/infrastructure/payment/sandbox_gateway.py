from __future__ import annotations

import hashlib
import hmac

from app.shared_kernel.infrastructure.config import get_settings


class SandboxPaymentGateway:
    """Local Sandbox Payment Gateway using HMAC-SHA256 webhook signatures."""

    def sign_webhook_payload(self, raw_body: bytes) -> str:
        secret = get_settings().payment_webhook_secret.encode("utf-8")
        return hmac.new(secret, raw_body, hashlib.sha256).hexdigest()

    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool:
        expected = self.sign_webhook_payload(raw_body)
        return hmac.compare_digest(expected, signature.strip().lower())

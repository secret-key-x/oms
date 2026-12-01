"""Підпис вихідних webhook. Ця ж логіка потрібна боту для перевірки (див. docs/BOT_INTEGRATION.md)."""
import hashlib
import hmac
import time


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify(secret: str, timestamp_header: str, signature_header: str, body: bytes,
           tolerance_seconds: int = 300, now: float | None = None) -> bool:
    try:
        ts = int(timestamp_header)
    except (TypeError, ValueError):
        return False
    if abs((time.time() if now is None else now) - ts) > tolerance_seconds:
        return False  # захист від повторного відтворення старого запиту
    return hmac.compare_digest(sign(secret, ts, body), signature_header or "")

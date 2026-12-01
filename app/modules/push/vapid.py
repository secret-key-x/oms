"""Ключі VAPID для Web Push: приватний (raw 32 байти) і публічний (стиснута точка P-256), обидва base64url."""
import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64u(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def generate_keys() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    return _b64u(private), public_from_private(_b64u(private))


def public_from_private(private_b64: str) -> str:
    key = ec.derive_private_key(int.from_bytes(_unb64u(private_b64), "big"), ec.SECP256R1())
    return _b64u(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings
from app.core.errors import DomainError


def _fernet() -> Fernet:
    key = get_settings().secrets_key
    if not key:
        raise DomainError("secrets_key_missing", 503)
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        raise DomainError("secrets_key_missing", 503)


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise DomainError("secrets_key_missing", 503, "Секрет webhook не вдалося розшифрувати: змінився SECRETS_KEY.")

import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import parse_qsl

# Без символів, які плутають: I, L, O, 0, 1. Усього 31 символ, 8 знаків дають ~8.5e11 варіантів.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_code(length: int = 8) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def format_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}" if len(code) == 8 else code


def normalize_code(raw: str) -> str:
    return raw.strip().upper().replace(" ", "").replace("-", "")


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_api_key() -> tuple[str, str, str]:
    """Повертає (повний ключ, префікс, sha256). Повний ключ показується один раз."""
    prefix = secrets.token_hex(4)
    full = f"oms_{prefix}_{secrets.token_urlsafe(32)}"
    return full, prefix, sha256_hex(full)


# ---- паролі (argon2id), імпорт ліниво, щоб чиста логіка тестувалась без залежностей ----
_hasher = None
_dummy_hash: str | None = None


def _ph():
    global _hasher
    if _hasher is None:
        from argon2 import PasswordHasher

        _hasher = PasswordHasher()
    return _hasher


def hash_password(password: str) -> str:
    return _ph().hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Завжди виконує перевірку хешу, навіть якщо користувача немає, щоб вирівняти час відповіді."""
    global _dummy_hash
    from argon2.exceptions import InvalidHashError, VerificationError

    if password_hash is None:
        if _dummy_hash is None:
            _dummy_hash = _ph().hash("dummy-password-for-timing")
        try:
            _ph().verify(_dummy_hash, password)
        except (VerificationError, InvalidHashError):
            pass
        return False
    try:
        return _ph().verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def verify_init_data_multi(init_data: str, tokens_csv: str, max_age_seconds: int = 3600) -> dict:
    """Перевіряє initData токенами всіх налаштованих ботів (через кому). Підходить, якщо Mini App відкривають із різних ботів."""
    tokens = [t.strip() for t in (tokens_csv or "").split(",") if t.strip()]
    if not tokens:
        raise InitDataError("bot_token_not_configured")
    last: InitDataError | None = None
    for token in tokens:
        try:
            return verify_init_data(init_data, token, max_age_seconds)
        except InitDataError as e:
            last = e
    raise last  # type: ignore[misc]


# ---- Telegram Mini App initData ----
class InitDataError(Exception):
    pass


def verify_init_data(
    init_data: str, bot_token: str, max_age_seconds: int = 3600, now: float | None = None
) -> dict:
    """Перевіряє підпис initData за https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    if not bot_token:
        raise InitDataError("bot_token_not_configured")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", None)
    if not received:
        raise InitDataError("missing_hash")
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise InitDataError("bad_signature")
    try:
        auth_date = int(pairs["auth_date"])
    except (KeyError, ValueError):
        raise InitDataError("bad_auth_date")
    now = time.time() if now is None else now
    if now - auth_date > max_age_seconds or auth_date - now > 60:
        raise InitDataError("expired")
    try:
        user = json.loads(pairs["user"])
    except (KeyError, ValueError):
        raise InitDataError("no_user")
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise InitDataError("no_user")
    return {"user": user, "auth_date": auth_date}

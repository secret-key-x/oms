from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "dev"  # dev | test | prod
    database_url: str
    cookie_secure: bool = True
    session_ttl_hours: int = 72
    login_code_ttl_minutes: int = 5
    link_code_ttl_hours: int = 72
    telegram_bot_token: str = ""  # для входу з Mini App; можна кілька токенів через кому (різні боти)
    secrets_key: str = ""  # ключ Fernet для шифрування секретів webhook
    public_base_url: str = ""  # напр. https://oms.example.com, для посилань у сповіщеннях
    webhook_allow_private: bool = False  # true лише для розробки: дозволяє webhook на localhost та внутрішні адреси
    webhook_timeout_seconds: float = 10.0
    inbound_max_body_bytes: int = 262_144  # ліміт тіла вхідного webhook
    vapid_private_key: str = ""  # Web Push: python -m app.cli gen-vapid-keys
    vapid_public_key: str = ""
    vapid_subject: str = "mailto:admin@example.com"
    page_size: int = 25
    attachments_dir: str = "/data/attachments"  # каталог вкладень (Docker-том), поза web-root
    attachment_max_bytes: int = 10_485_760  # ліміт одного файлу
    attachment_max_per_task: int = 20


@lru_cache
def get_settings() -> Settings:
    return Settings()

import datetime as dt
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.normalize import normalize_username, parse_date


class _MemberFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_id: str | None = Field(None, max_length=128)
    telegram_id: int | None = Field(None, gt=0)
    telegram_username: str | None = None
    birth_date: dt.date | None = None
    group_name: str | None = Field(None, max_length=64)
    department_id: uuid.UUID | None = None

    @field_validator("telegram_username", mode="before")
    @classmethod
    def _username(cls, v):
        return normalize_username(v)

    @field_validator("birth_date", mode="before")
    @classmethod
    def _birth(cls, v):
        return parse_date(v)

    @field_validator("external_id", "group_name", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v


class MemberIn(_MemberFields):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class MemberPatch(_MemberFields):
    first_name: str | None = Field(None, min_length=1, max_length=100)
    last_name: str | None = Field(None, min_length=1, max_length=100)


class BulkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    members: list[dict] = Field(min_length=1, max_length=500)


class LinkConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=4, max_length=32)
    telegram_id: int = Field(gt=0)
    telegram_username: str | None = None

    @field_validator("telegram_username", mode="before")
    @classmethod
    def _username(cls, v):
        return normalize_username(v)


class LoginCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    telegram_id: int = Field(gt=0)


class MemberOut(BaseModel):
    id: uuid.UUID
    external_id: str | None
    first_name: str
    last_name: str
    telegram_id: int | None
    telegram_username: str | None
    telegram_status: str
    birth_date: dt.date | None
    group_name: str | None
    department_id: uuid.UUID | None
    department_name: str | None
    is_active: bool
    updated_at: dt.datetime

    @classmethod
    def from_view(cls, v: dict) -> "MemberOut":
        return cls(**{k: v[k] for k in cls.model_fields})

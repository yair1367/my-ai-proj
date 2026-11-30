"""Request bodies."""
from typing import Literal

from pydantic import BaseModel, EmailStr, Field

MODEL_PATTERN = r"^[A-Za-z0-9._/\-]{1,100}$"
DEFAULT_MODEL = "gemini-3.1-flash-lite"


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=200)
    invite_code: str | None = Field(default=None, max_length=200)


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=200)


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9_. \-]*$")
    kind: Literal["postgres", "redshift"]
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=500)
    sslmode: Literal["require", "verify-full"] = "require"


class ApprovalIn(BaseModel):
    approve: bool


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    model: str = Field(default=DEFAULT_MODEL, pattern=MODEL_PATTERN)


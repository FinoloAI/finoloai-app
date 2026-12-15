from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from finolo_engine.backtest import PRESETS
from finolo_engine.scoring import MODELS


def _check_password(v: str) -> str:
    if len(v) < 8:
        raise ValueError("Password must be at least 8 characters")
    if v.isdigit() or v.isalpha():
        raise ValueError("Password must mix letters and numbers/symbols")
    return v


class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)
    full_name: str = Field(default="", max_length=120)

    _pw = field_validator("password")(_check_password)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: str = Field(max_length=128)

    _pw = field_validator("new_password")(_check_password)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str
    lookback_days: int
    created_at: datetime


class PreferencesIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    lookback_days: int | None = Field(default=None, ge=60, le=730)


class GrowwConnectIn(BaseModel):
    method: Literal["totp", "api_key"]
    api_key: str = Field(min_length=8, max_length=4096)
    secret: str = Field(min_length=8, max_length=4096)


class GrowwStatusOut(BaseModel):
    connected: bool
    method: str | None = None
    status: str | None = None
    last_error: str | None = None
    last_synced_at: datetime | None = None
    demo_available: bool = False


class HoldingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    trading_symbol: str
    isin: str | None
    quantity: float
    average_price: float
    synced_at: datetime


class LabIn(BaseModel):
    preset: str | None = None
    formation_start: date | None = None
    formation_end: date | None = None
    holding_days: int | None = Field(default=None, ge=5, le=252)
    model: str = "beta_garch"
    universe: Literal["notebook15", "nifty50"] = "notebook15"
    top_n: int = Field(default=5, ge=1, le=10)

    @field_validator("model")
    @classmethod
    def _model(cls, v):
        if v not in MODELS:
            raise ValueError(f"Unknown model. Choose one of: {', '.join(MODELS)}")
        return v

    @field_validator("preset")
    @classmethod
    def _preset(cls, v):
        if v is not None and v not in {p["key"] for p in PRESETS}:
            raise ValueError("Unknown preset")
        return v

    @model_validator(mode="after")
    def _dates(self):
        if not self.preset and not (self.formation_start and self.formation_end and self.holding_days):
            raise ValueError("Choose a preset, or give formation_start, formation_end and holding_days")
        return self


class LabSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: str
    params: dict
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class LabOut(LabSummaryOut):
    result: dict | None

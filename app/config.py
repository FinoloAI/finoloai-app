from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Core ---
    environment: Literal["development", "production", "test"] = "development"
    database_url: str = "sqlite:///./finolo.db"

    # Secret used to sign session JWTs. MUST be overridden in production.
    jwt_secret: str = "dev-insecure-change-me"
    jwt_algorithm: str = "HS256"
    session_ttl_hours: int = 24 * 7
    cookie_name: str = "finolo_session"
    cookie_secure: bool = False  # True in production (HTTPS)
    cookie_domain: str | None = None

    # Fernet key (urlsafe base64, 32 bytes) used to encrypt Groww credentials at rest.
    # Generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    encryption_key: str = ""

    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:3000"])

    # --- Rate limits ---
    auth_rate_limit: str = "10/minute"

    # --- Analytics ---
    market_index: str = "^NSEI"
    default_lookback_days: int = 180
    # SEBI: unregistered education may not use recent price data to name or display
    # securities. Applies to the screener and Strategy Lab (public, market-wide data).
    # The Jan 2025 circular set 3 months; a 2026 circular reportedly set 30 days from
    # 1 Jul 2026. Confirm the current figure on sebi.gov.in and set it here.
    public_data_lag_days: int = 90
    price_cache_seconds: int = 900
    enable_lstm: bool = True  # Strategy Lab only; falls back if TensorFlow is missing
    lstm_window: int = 10
    lstm_epochs: int = 10

    # --- Worker ---
    run_worker_in_api: bool = False  # local dev convenience: process lab runs inside the API
    worker_poll_seconds: float = 2.0
    prewarm_hour_ist: int = 16  # refresh the screener snapshot daily after market close
    prewarm_minute_ist: int = 15

    # --- Groww ---
    groww_timeout_seconds: int = 15
    demo_mode: bool = True  # allow a "demo portfolio" connection (disable in production)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v):
        if isinstance(v, str) and not v.startswith("["):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    def validate_for_production(self) -> None:
        if self.environment != "production":
            return
        problems = []
        if self.jwt_secret.startswith("dev-") or len(self.jwt_secret) < 32:
            problems.append("JWT_SECRET must be a random string of at least 32 chars")
        if not self.encryption_key:
            problems.append("ENCRYPTION_KEY must be set")
        if not self.cookie_secure:
            problems.append("COOKIE_SECURE must be true")
        if self.database_url.startswith("sqlite"):
            problems.append("DATABASE_URL should point to PostgreSQL")
        if problems:
            raise RuntimeError("Invalid production configuration: " + "; ".join(problems))


@lru_cache
def get_settings() -> Settings:
    return Settings()

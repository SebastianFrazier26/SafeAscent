"""
Application configuration settings.

Settings is the single source of runtime configuration: application code reads
`settings.<FIELD>` and never the process environment directly. `.env.example`
at the repo root must list exactly these fields plus the frontend `VITE_*`
build args (enforced by tests/test_env_example_parity.py).
"""
import json
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Production only: an unset CORS_ORIGINS on a deployed service must not admit
# localhost. Local dev sets it explicitly (docker-compose.yml, .env.example).
DEFAULT_CORS_ORIGINS = [
    "https://safeascent.us",
    "https://www.safeascent.us",
]


class Settings(BaseSettings):
    """Application settings."""

    # Required, no default: a missing value must fail startup rather than fall
    # back to a guessed local database.
    DATABASE_URL: str

    REDIS_URL: str = "redis://localhost:6379/0"
    CACHE_REDIS_URL: str | None = None
    CELERY_BROKER_URL: str | None = None
    CELERY_RESULT_BACKEND: str | None = None

    API_V1_PREFIX: str = "/api/v1"
    PROJECT_NAME: str = "SafeAscent"

    # Defaults to production so an unset variable on a deployed service never
    # enables development-only behavior.
    ENVIRONMENT: Literal["development", "test", "production"] = "production"
    SQL_ECHO: bool = False

    # Admin queue/cache routes (backend/app/api/v1/admin.py) are off by
    # default and only mounted when this is set.
    ENABLE_ADMIN_ROUTES: bool = False

    # CORS - accepts comma-separated or JSON array.
    # NoDecode: pydantic-settings otherwise JSON-decodes list-typed env vars
    # before validators run, which raises SettingsError on comma-separated input.
    CORS_ORIGINS: Annotated[list[str], NoDecode] = DEFAULT_CORS_ORIGINS

    # Per-IP limits on /api/v1 (app.ratelimit). Hops: how many proxies in front of the API append
    # to X-Forwarded-For; 0 reads the socket peer. Set it to the real count (Railway's edge: 1,
    # to confirm), or every client shares the proxy's budget.
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_TRUSTED_PROXY_HOPS: int = 0

    OPEN_METEO_API_KEY: str | None = None
    USE_VECTORIZED_ALGORITHM: bool = True
    SKIP_WEATHER_STATISTICS: bool = False

    # Unset: no error tracking (local, CI). The DSN is not a secret in Sentry's model, but it stays
    # out of the repo like any other per-deploy value.
    SENTRY_DSN: str | None = None
    SENTRY_TRACES_SAMPLE_RATE: float = Field(default=0.05, ge=0.0, le=1.0)

    HEALTHCHECKS_NIGHTLY_URL: str | None = None
    HEALTHCHECKS_BEAT_URL: str | None = None
    HEALTHCHECKS_CATALOG_URL: str | None = None
    WORKER_HEARTBEAT_TTL_SECONDS: int = 120

    # Phase 2 data jobs connect as the least-privilege ingest role; never set on the API.
    INGEST_DATABASE_URL: str | None = None
    # P2-9: false makes mp_ticks missing ("disabled") in every new exposure snapshot (the removal drill).
    EXPOSURE_ENABLE_MP_TICKS: bool = True

    # P3 trainer role: the owner's Mac only (backend/.env.trainer), never a service and never a GitHub secret (F48).
    TRAINER_DATABASE_URL: str | None = None
    # D3 held-link proposals read as the read-only analyst role (app.data.repair.held_links); owner's Mac only.
    ANALYST_DATABASE_URL: str | None = None
    # P3: 35-day dead-man check for the monthly training run.
    HEALTHCHECKS_TRAIN_URL: str | None = None
    # P3: daily heartbeat of the stored-score job.
    HEALTHCHECKS_SCORES_URL: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=True,
        # A ValidationError's "missing field" message embeds the whole
        # resolved input dict, so without this, a credential in any other
        # field (REDIS_URL, CELERY_BROKER_URL, ...) leaks into the
        # DATABASE_URL fail-loud error at import time.
        hide_input_in_errors=True,
    )

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        """Parse comma-separated or JSON array CORS_ORIGINS env value."""
        if isinstance(value, list):
            return value
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            parsed: list[str] = json.loads(stripped)
            return parsed
        return [origin.strip() for origin in stripped.split(",") if origin.strip()]

    @property
    def cache_redis_url(self) -> str:
        """Redis URL for application cache operations."""
        return self.CACHE_REDIS_URL or self.REDIS_URL

    @property
    def celery_broker_url(self) -> str:
        """Redis URL for Celery broker."""
        return self.CELERY_BROKER_URL or self.REDIS_URL

    @property
    def celery_result_backend(self) -> str:
        """Redis URL for Celery result backend."""
        return self.CELERY_RESULT_BACKEND or self.REDIS_URL


settings = Settings()

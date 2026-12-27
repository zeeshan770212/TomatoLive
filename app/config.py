"""Typed settings. Document 07, Section 7.2 owns the names and defaults."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_JWT_SECRET = "replace-with-a-secure-secret"


# "off", because an empty setting means its default.
MAP_SERVER = r"^(https?://\S+|off)$"


class Settings(BaseSettings):
    # hide_input_in_errors keeps secrets out of startup validation messages.
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_ignore_empty=True, hide_input_in_errors=True
    )

    app_env: Literal["development", "test", "evaluation", "production"] = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(8000, ge=1, le=65535)
    service_name: Literal["api", "worker", "scheduler", "migrate"] = "api"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    metrics_enabled: bool = True

    database_url: SecretStr
    database_pool_size: int = Field(10, ge=1)
    database_max_overflow: int = Field(10, ge=0)

    redis_url: SecretStr
    celery_broker_url: SecretStr
    celery_result_backend: SecretStr | None = None

    jwt_secret_key: SecretStr
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_access_token_expire_minutes: int = Field(15, ge=1)
    refresh_token_expire_days: int = Field(30, ge=1)
    data_encryption_key: SecretStr | None = None
    password_hash_scheme: Literal["argon2id"] = "argon2id"

    public_url: str = Field("http://localhost:8000", pattern=r"^https?://[^/\s]+/?$")
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_issuer_url: str = Field("https://accounts.google.com", pattern=r"^https?://\S+[^/\s]$")

    payment_webhook_secret: SecretStr
    payment_webhook_tolerance_seconds: int = Field(300, ge=1)

    razorpay_key_id: str | None = None
    razorpay_key_secret: SecretStr | None = None
    razorpay_webhook_secret: SecretStr | None = None
    razorpay_api_url: str = Field("https://api.razorpay.com/v1", pattern=r"^https?://\S+[^/\s]$")

    enable_eval_endpoints: bool = False
    enable_test_logins: bool = False
    eval_max_riders: int = Field(500, ge=1)
    eval_max_restaurants: int = Field(100, ge=1)
    eval_max_customers: int = Field(1000, ge=1)
    eval_token_expire_minutes: int = Field(1440, ge=1)

    delivery_max_distance_m: int = Field(8000, ge=1)
    delivery_fee_base_minor: int = Field(2500, ge=0)
    delivery_fee_included_m: int = Field(2000, ge=0)
    delivery_fee_per_km_minor: int = Field(800, ge=0)
    food_tax_percent: int = Field(5, ge=0, le=100)
    delivery_tax_percent: int = Field(18, ge=0, le=100)

    email_provider: Literal["log", "smtp"] = "log"
    email_from: str = "Tomato Live <hello@tomato-live.invalid>"
    smtp_host: str = "localhost"
    smtp_port: int = Field(1025, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_starttls: bool = False

    order_payment_timeout_minutes: int = Field(15, ge=1)
    order_accept_timeout_minutes: int = Field(10, ge=1)
    order_preparation_grace_minutes: int = Field(60, ge=1)
    order_rider_search_timeout_minutes: int = Field(45, ge=1)

    rate_limit_enabled: bool = True
    rate_limit_user_per_minute: int = Field(600, ge=1)
    rate_limit_location_per_minute: int = Field(120, ge=1)
    rate_limit_support_per_minute: int = Field(30, ge=1)
    rate_limit_places_per_minute: int = Field(60, ge=1)
    rate_limit_auth_per_minute: int = Field(30, ge=1)

    dispatch_initial_radius_m: int = Field(3000, ge=1)
    dispatch_max_radius_m: int = Field(8000, ge=1)
    dispatch_radius_expansion_factor: float = Field(1.5, gt=1)
    dispatch_candidate_batch_size: int = Field(100, ge=1)
    dispatch_offer_timeout_seconds: int = Field(30, ge=1)
    dispatch_no_candidate_retry_seconds: int = Field(5, ge=1)
    dispatch_max_task_retries: int = Field(8, ge=0)
    dispatch_retry_base_seconds: int = Field(1, ge=1)
    dispatch_retry_max_seconds: int = Field(60, ge=1)
    dispatch_batching_enabled: bool = True
    dispatch_batch_max_detour_m: int = Field(1000, ge=0)
    dispatch_surge_enabled: bool = True
    dispatch_surge_min_waiting: int = Field(5, ge=1)
    dispatch_surge_max_radius_m: int = Field(12000, ge=1)

    rider_offline_seconds: int = Field(60, ge=1)
    rider_location_sweep_interval_seconds: int = Field(5, ge=1)
    rider_location_metadata_ttl_seconds: int = Field(300, ge=1)
    rider_location_max_accuracy_meters: float = Field(250, gt=0)

    eta_default_speed_kmph: float = Field(20, gt=0)
    eta_road_distance_multiplier: float = Field(1.3, ge=1)
    eta_pickup_handling_minutes: float = Field(3, ge=0)
    eta_min_minutes: int = Field(1, ge=0)
    eta_max_minutes: int = Field(180, ge=1)
    eta_min_recalc_interval_seconds: int = Field(0, ge=0)
    routing_url: str = Field("https://router.project-osrm.org", pattern=MAP_SERVER)
    geocoding_url: str = Field("https://photon.komoot.io", pattern=MAP_SERVER)

    sse_heartbeat_interval_seconds: int = Field(15, ge=1)
    sse_client_buffer_max_events: int = Field(100, ge=1)
    sse_max_connections_per_process: int = Field(1000, ge=1)

    outbox_poll_interval_seconds: float = Field(1, gt=0)
    outbox_batch_size: int = Field(100, ge=1)

    ai_provider: Literal["mock", "gemini", "groq"] = "mock"
    ai_api_key: SecretStr | None = None
    ai_model: str | None = None
    ai_request_timeout_seconds: float = Field(20, gt=0)

    @field_validator("database_url", mode="before")
    @classmethod
    def _use_psycopg_driver(cls, value: object) -> object:
        """Accept the plain URLs hosting providers hand out."""
        if isinstance(value, str):
            for prefix in ("postgresql://", "postgres://"):
                if value.startswith(prefix):
                    return "postgresql+psycopg://" + value.removeprefix(prefix)
        return value

    @model_validator(mode="after")
    def _check_combinations(self) -> Self:
        if self.dispatch_max_radius_m < self.dispatch_initial_radius_m:
            raise ValueError("DISPATCH_MAX_RADIUS_M must be >= DISPATCH_INITIAL_RADIUS_M")
        if self.eta_max_minutes < self.eta_min_minutes:
            raise ValueError("ETA_MAX_MINUTES must be >= ETA_MIN_MINUTES")
        if self.app_env in ("evaluation", "production"):
            secret = self.jwt_secret_key.get_secret_value()
            if secret == PLACEHOLDER_JWT_SECRET or len(secret) < 32:
                raise ValueError("JWT_SECRET_KEY must be a unique value of at least 32 characters")
        if self.app_env == "production" and self.enable_eval_endpoints:
            raise ValueError("ENABLE_EVAL_ENDPOINTS must be false in production")
        if self.app_env == "production" and self.enable_test_logins:
            raise ValueError("ENABLE_TEST_LOGINS must be false in production")
        if self.app_env == "production" and self.data_encryption_key is None:
            raise ValueError("DATA_ENCRYPTION_KEY is required in production")
        if self.app_env == "production" and not (
            self.email_provider == "smtp" and self.smtp_starttls
        ):
            raise ValueError("Production requires EMAIL_PROVIDER=smtp and SMTP_STARTTLS=true")
        if (
            self.app_env == "production"
            and self.google_client_id
            and not self.public_url.startswith("https://")
        ):
            raise ValueError("Google sign-in in production requires an https:// PUBLIC_URL")
        if bool(self.razorpay_key_id) != bool(self.razorpay_key_secret):
            raise ValueError("Set both RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET, or neither")
        if self.razorpay_key_id and not self.razorpay_key_id.startswith("rzp_test_"):
            raise ValueError("RAZORPAY_KEY_ID must be a test key (rzp_test_...)")
        # The brief fixes both values, so a stray override must not reach the evaluators.
        if self.app_env == "evaluation" and (
            self.dispatch_offer_timeout_seconds != 30 or self.rider_offline_seconds != 60
        ):
            raise ValueError(
                "Evaluation requires DISPATCH_OFFER_TIMEOUT_SECONDS=30 and RIDER_OFFLINE_SECONDS=60"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()

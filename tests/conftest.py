import os
import re

# `pytest -n 4` runs four processes, each with its own database and pair of Redis databases.
WORKER = int(re.sub(r"\D", "", os.environ.get("PYTEST_XDIST_WORKER", "0")))
POSTGRES = os.environ.get("TEST_POSTGRES", "postgresql://tomato:tomato@127.0.0.1:55432")
REDIS = os.environ.get("TEST_REDIS", "redis://127.0.0.1:56379")

# Set before any app import: settings are read once and cached.
os.environ.update(
    APP_ENV="test",
    DATABASE_URL=f"{POSTGRES}/tomato_{WORKER}_test",
    REDIS_URL=f"{REDIS}/{WORKER * 2}",
    CELERY_BROKER_URL=f"{REDIS}/{WORKER * 2 + 1}",
    JWT_SECRET_KEY="test-only-jwt-secret-of-sufficient-length",
    PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test",
    ENABLE_EVAL_ENDPOINTS="true",
    AI_PROVIDER="mock",
    ROUTING_URL="off",
    GEOCODING_URL="off",
    # Hundreds of requests come from one address; tests of the limits switch them on.
    RATE_LIMIT_ENABLED="false",
)

from app.config import Settings  # noqa: E402

# A developer's .env must not influence tests.
Settings.model_config["env_file"] = None

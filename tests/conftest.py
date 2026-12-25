import os

# Set before any app import: settings are read once and cached.
os.environ.update(
    APP_ENV="test",
    DATABASE_URL=os.environ.get(
        "TEST_DATABASE_URL", "postgresql://tomato:tomato@127.0.0.1:55432/tomato_test"
    ),
    REDIS_URL=os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:56379/0"),
    CELERY_BROKER_URL=os.environ.get("TEST_BROKER_URL", "redis://127.0.0.1:56379/1"),
    JWT_SECRET_KEY="test-only-jwt-secret-of-sufficient-length",
    PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test",
    ENABLE_EVAL_ENDPOINTS="true",
)

from app.config import Settings  # noqa: E402

# A developer's .env must not influence tests.
Settings.model_config["env_file"] = None

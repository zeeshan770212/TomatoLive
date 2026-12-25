from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api import health
from app.config import get_settings
from app.errors import register_error_handlers
from app.observability import APP_INFO, RequestContextMiddleware, configure_logging


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.service_name, settings.log_level)
    APP_INFO.labels(settings.service_name, settings.app_env).set(1)

    app = FastAPI(
        title="Tomato Live",
        version="0.1.0",
        description="Order dispatch and live tracking for a single-city delivery service.",
    )
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)

    if settings.metrics_enabled:

        @app.get("/metrics", include_in_schema=False)
        def metrics() -> Response:
            return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api import health
from app.api.types import errors
from app.config import get_settings
from app.errors import register_error_handlers
from app.modules.auth.router import router as auth_router
from app.modules.catalog.router import router as catalog_router
from app.modules.evaluation.router import router as evaluation_router
from app.modules.orders.router import router as orders_router
from app.modules.payments.router import router as payments_router
from app.observability import APP_INFO, RequestContextMiddleware, configure_logging


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.service_name, settings.log_level)
    APP_INFO.labels(settings.service_name, settings.app_env).set(1)

    app = FastAPI(
        title="Tomato Live",
        version="0.1.0",
        description="Order dispatch and live tracking for a single-city delivery service.",
        responses=errors(422),
    )
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    for router in (auth_router, catalog_router, orders_router, payments_router, health.router):
        app.include_router(router)
    if settings.enable_eval_endpoints:
        app.include_router(evaluation_router)

    if settings.metrics_enabled:

        @app.get("/metrics", include_in_schema=False)
        def metrics() -> Response:
            return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()

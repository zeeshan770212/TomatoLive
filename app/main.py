from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health, metrics
from app.api.types import errors
from app.api.web import mount_web
from app.config import get_settings
from app.errors import register_error_handlers
from app.modules.auth.router import router as auth_router
from app.modules.catalog.photos import router as photos_router
from app.modules.catalog.router import router as catalog_router
from app.modules.customers.router import router as customers_router
from app.modules.dispatch.router import router as dispatch_router
from app.modules.evaluation.router import router as evaluation_router
from app.modules.locations.router import router as locations_router
from app.modules.onboarding.router import router as onboarding_router
from app.modules.operations.router import router as operations_router
from app.modules.orders.messages import router as messages_router
from app.modules.orders.router import router as orders_router
from app.modules.payments import razorpay
from app.modules.payments.router import checkout_router
from app.modules.payments.router import router as payments_router
from app.modules.places.router import router as places_router
from app.modules.pricing.coupons import router as coupons_router
from app.modules.staff.router import router as staff_router
from app.modules.support.router import router as support_router
from app.modules.tracking.hub import Hub
from app.modules.tracking.router import router as tracking_router
from app.observability import APP_INFO, RequestContextMiddleware, configure_logging


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.tracking = hub = Hub(get_settings().redis_url.get_secret_value())
    hub.start()
    yield
    await hub.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.service_name, settings.log_level)
    APP_INFO.labels(settings.service_name, settings.app_env).set(1)

    app = FastAPI(
        title="Tomato Live",
        version="0.1.0",
        description="Order dispatch and live tracking for a single-city delivery service.",
        responses=errors(422),
        lifespan=_lifespan,
    )
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    for router in (
        auth_router,
        customers_router,
        onboarding_router,
        staff_router,
        catalog_router,
        photos_router,
        orders_router,
        messages_router,
        coupons_router,
        payments_router,
        locations_router,
        places_router,
        dispatch_router,
        tracking_router,
        support_router,
        operations_router,
        health.router,
    ):
        app.include_router(router)
    # Without Razorpay every payment is approved, which must never happen where food is really sold.
    if settings.app_env != "production" or razorpay.enabled():
        app.include_router(checkout_router)
    if settings.enable_eval_endpoints:
        app.include_router(evaluation_router)

    if settings.metrics_enabled:
        app.include_router(metrics.router)

    mount_web(app)
    return app


app = create_app()

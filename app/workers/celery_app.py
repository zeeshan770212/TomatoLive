"""Celery application shared by the worker and the scheduler."""

import logging
from typing import Any

from celery import Celery
from celery.signals import setup_logging, task_postrun, task_prerun

from app.config import get_settings
from app.observability import configure_logging, task_id_var

settings = get_settings()

celery_app = Celery(
    "tomato",
    broker=settings.celery_broker_url.get_secret_value(),
    backend=settings.celery_result_backend and settings.celery_result_backend.get_secret_value(),
    include=["app.workers.tasks"],
)
celery_app.conf.update(
    # Acknowledge after the work commits. A crashed worker's task is redelivered, so every
    # task must tolerate running twice.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    # Redis redelivers unacknowledged messages after this long. It must exceed the longest
    # countdown (30s offer expiry, 60s retry cap), or delayed tasks are duplicated.
    broker_transport_options={"visibility_timeout": 180, "socket_connect_timeout": 5},
    broker_connection_retry_on_startup=True,
    task_soft_time_limit=45,
    task_time_limit=60,
    task_ignore_result=True,
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    task_default_queue="maintenance",
    task_routes={"dispatch.*": {"queue": "dispatch"}},
    beat_schedule={
        "worker-heartbeat": {
            "task": "system.heartbeat",
            "schedule": 10.0,
            # Heartbeats queued while no worker was running are worthless.
            "options": {"expires": 10},
        },
        # Overlapping runs are safe: each claims different events.
        "publish-outbox": {
            "task": "outbox.publish",
            "schedule": settings.outbox_poll_interval_seconds,
            "options": {"expires": 5},
        },
        # Expires unanswered offers, so the next rider is asked within about a second.
        "recover-dispatch": {
            "task": "dispatch.recover",
            "schedule": 1.0,
            "options": {"expires": 5},
        },
        "check-dispatch-invariants": {
            "task": "dispatch.check_invariants",
            "schedule": 60.0,
            "options": {"expires": 30},
        },
        "cancel-overdue-orders": {
            "task": "orders.cancel_overdue",
            "schedule": 10.0,
            "options": {"expires": 10},
        },
        "check-unconfirmed-payments": {
            "task": "payments.check_unconfirmed",
            "schedule": 20.0,
            "options": {"expires": 20},
        },
        "refund-waiting-orders": {
            "task": "payments.refund_due",
            "schedule": 20.0,
            "options": {"expires": 20},
        },
        "clean-up-sign-ins": {
            "task": "auth.cleanup",
            "schedule": 3600.0,
            "options": {"expires": 600},
        },
        "sweep-offline-riders": {
            "task": "locations.sweep",
            "schedule": float(settings.rider_location_sweep_interval_seconds),
            "options": {"expires": settings.rider_location_sweep_interval_seconds},
        },
    },
)


@setup_logging.connect
def _configure_logging(**_: Any) -> None:
    configure_logging(settings.service_name, settings.log_level)
    # Celery logs every task start and finish at INFO, which is several lines a second here.
    for name in ("celery.app.trace", "celery.worker.strategy", "celery.beat"):
        logging.getLogger(name).setLevel(logging.WARNING)


@task_prerun.connect
def _bind_task_id(task_id: str, **_: Any) -> None:
    task_id_var.set(task_id)


@task_postrun.connect
def _clear_task_id(**_: Any) -> None:
    task_id_var.set(None)

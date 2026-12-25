"""Celery application shared by the worker and the scheduler."""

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
    broker_transport_options={"visibility_timeout": 180},
    broker_connection_retry_on_startup=True,
    task_soft_time_limit=45,
    task_time_limit=60,
    task_ignore_result=True,
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    task_default_queue="maintenance",
    beat_schedule={
        "worker-heartbeat": {
            "task": "system.heartbeat",
            "schedule": 10.0,
            # Heartbeats queued while no worker was running are worthless.
            "options": {"expires": 10},
        },
    },
)


@setup_logging.connect
def _configure_logging(**_: Any) -> None:
    configure_logging(settings.service_name, settings.log_level)


@task_prerun.connect
def _bind_task_id(task_id: str, **_: Any) -> None:
    task_id_var.set(task_id)


@task_postrun.connect
def _clear_task_id(**_: Any) -> None:
    task_id_var.set(None)

from celery import Celery

from app.config import settings

celery_app = Celery(
    "stitch",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks"],  # the worker only imports this module, so tasks must be listed here
)
celery_app.conf.task_default_queue = "stitch"

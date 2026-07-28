from celery import Celery

from stitch.config import settings

celery_app = Celery("stitch", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.task_default_queue = "stitch"

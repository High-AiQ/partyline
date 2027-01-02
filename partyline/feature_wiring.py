"""Routes and background tasks of self-contained features, so ``server.py`` wires them in one call each."""

import asyncio

from . import cron_scheduler, features, heartbeat_scheduler
from .cron_routes import cron_router
from .notification_routes import notification_router


def register_features(app, runtime) -> None:
    app.include_router(notification_router(runtime))
    app.include_router(cron_router(runtime))


def start_feature_tasks(runtime, tasks: list) -> None:
    """Start the features' loops; the server cancels ``tasks`` before it stops any process."""
    if features.enabled("heartbeat"):
        tasks.append(asyncio.create_task(heartbeat_scheduler.run(runtime)))
    tasks.append(asyncio.create_task(cron_scheduler.run(runtime)))

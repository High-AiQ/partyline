"""Routes of self-contained features, so ``server.py`` registers them in one call."""

from .notification_routes import notification_router


def register_features(app, runtime) -> None:
    app.include_router(notification_router(runtime))

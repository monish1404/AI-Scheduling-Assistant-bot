from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.api import auth, calendar, chat, health
from app.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    if settings.environment != "development" and settings.session_secret == "dev-only-change-me":
        raise RuntimeError("Set SESSION_SECRET outside development")

    app = FastAPI(title=settings.app_name, version="0.2.0")
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="ss_session",
        same_site="lax",
        https_only=settings.secure_cookies,
        max_age=14 * 24 * 3600,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for module in (health, auth, calendar, chat):
        app.include_router(module.router, prefix="/api")
    return app


app = create_app()

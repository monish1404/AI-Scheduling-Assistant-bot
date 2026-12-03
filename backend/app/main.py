import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.api import auth, calendar, chat, health, preferences, reminders
from app.config import get_settings
from app.db import SessionLocal
from app.security import get_cipher
from app.services.reminders import reminder_loop


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    task = None
    if settings.reminder_sync_seconds > 0 and settings.token_encryption_key:
        task = asyncio.create_task(
            reminder_loop(SessionLocal, settings, get_cipher(), settings.reminder_sync_seconds)
        )
    yield
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def create_app() -> FastAPI:
    settings = get_settings()
    if settings.environment != "development" and settings.session_secret == "dev-only-change-me":
        raise RuntimeError("Set SESSION_SECRET outside development")

    app = FastAPI(title=settings.app_name, version="0.5.0", lifespan=lifespan)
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
    for module in (health, auth, calendar, chat, preferences, reminders):
        app.include_router(module.router, prefix="/api")
    return app


app = create_app()

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.api import auth, calendar, chat, health, preferences, reminders, slack
from app.config import get_settings
from app.db import SessionLocal
from app.security import get_cipher
from app.services.reminders import reminder_loop


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    tasks: list[asyncio.Task] = []
    if settings.reminder_sync_seconds > 0 and settings.token_encryption_key:
        tasks.append(
            asyncio.create_task(
                reminder_loop(SessionLocal, settings, get_cipher(), settings.reminder_sync_seconds)
            )
        )
    async with contextlib.AsyncExitStack() as stack:
        if settings.slack_enabled:
            try:
                await start_slack(app, settings, stack, tasks)
            except Exception:  # a Slack problem shouldn't take the web app down
                logging.getLogger(__name__).exception("Slack bot failed to start")
        yield
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def start_slack(app: FastAPI, settings, stack: contextlib.AsyncExitStack, tasks) -> None:
    """Run the Slack bot inside this process (see README, "Slack bot")."""
    import httpx

    from app.deps import get_anthropic
    from app.slack import wiring

    http = await stack.enter_async_context(httpx.AsyncClient(timeout=15))
    bolt_app, bot = wiring.build(settings, get_anthropic(settings), http)
    if settings.slack_app_token:
        from slack_bolt.adapter.socket_mode.aiohttp import AsyncSocketModeHandler

        handler = AsyncSocketModeHandler(bolt_app, settings.slack_app_token)

        async def socket_mode() -> None:
            # In the background: the web app starts even if Slack is slow or unreachable,
            # and the client keeps reconnecting on its own.
            try:
                await handler.connect_async()
                await asyncio.Event().wait()
            finally:
                await handler.close_async()

        tasks.append(asyncio.create_task(socket_mode()))
    else:
        from slack_bolt.adapter.fastapi.async_handler import AsyncSlackRequestHandler

        app.state.slack_handler = AsyncSlackRequestHandler(bolt_app)
    tasks.append(asyncio.create_task(wiring.reminder_loop(bot)))


def create_app() -> FastAPI:
    settings = get_settings()
    if settings.environment != "development" and settings.session_secret == "dev-only-change-me":
        raise RuntimeError("Set SESSION_SECRET outside development")

    app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="session",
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
    for module in (health, auth, calendar, chat, preferences, reminders, slack):
        app.include_router(module.router, prefix="/api")
    if settings.static_dir:
        serve_frontend(app, Path(settings.static_dir))
    return app


def serve_frontend(app: FastAPI, root: Path) -> None:
    """Serve the built React app, sending unknown paths to index.html (client routing)."""
    root = root.resolve()
    index = root / "index.html"
    if not index.is_file():
        raise RuntimeError(f"STATIC_DIR {root} has no index.html; build the frontend first")
    if (root / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def frontend(path: str) -> FileResponse:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "Not found")
        file = (root / path).resolve()
        if path and file.is_file() and file.is_relative_to(root):
            return FileResponse(file)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


app = create_app()

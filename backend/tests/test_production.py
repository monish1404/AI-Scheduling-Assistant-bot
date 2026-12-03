"""Production bits: serving the built frontend, and database URLs from hosting providers."""

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.main import serve_frontend


@pytest.fixture
def site(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<div id=root></div>")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    (tmp_path.parent / "secret.txt").write_text("nope")
    app = FastAPI()

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    serve_frontend(app, tmp_path)
    return app


async def test_serves_app_assets_and_spa_fallback(site):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=site), base_url="http://t") as c:
        assert (await c.get("/")).text == "<div id=root></div>"
        assert (await c.get("/assets/app.js")).text == "console.log(1)"
        assert (await c.get("/favicon.svg")).text == "<svg/>"
        assert (await c.get("/some/client/route")).text == "<div id=root></div>"
        assert (await c.get("/api/health")).json() == {"status": "ok"}
        assert (await c.get("/api/missing")).status_code == 404
        # No escaping the static folder.
        assert "nope" not in (await c.get("/..%2Fsecret.txt")).text


def test_requires_a_built_frontend(tmp_path):
    with pytest.raises(RuntimeError, match="index.html"):
        serve_frontend(FastAPI(), tmp_path)


@pytest.mark.parametrize(
    "given",
    [
        "postgres://u:p@h:5432/db",
        "postgresql://u:p@h:5432/db",
        "postgresql+asyncpg://u:p@h:5432/db",
    ],
)
def test_database_url_uses_asyncpg(given):
    assert Settings(database_url=given).database_url == "postgresql+asyncpg://u:p@h:5432/db"

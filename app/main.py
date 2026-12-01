"""FastAPI app: JSON API under /api, dashboard served from /."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from .api.routes import router
from .config import PROJECT_ROOT, Settings, settings
from .state import AppState

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(cfg: Settings | None = None, train: bool = True) -> FastAPI:
    cfg = cfg or settings

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.app_state.load(train=train)
        yield

    app = FastAPI(title="Burgertone IMS", version="2.0", lifespan=lifespan)
    app.state.app_state = AppState(cfg)

    @app.middleware("http")
    async def revalidate(request: Request, call_next):
        # Make browsers check for a newer app.js/styles.css instead of using a stale copy.
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response

    app.include_router(router)
    app.mount("/", StaticFiles(directory=PROJECT_ROOT / "web", html=True), name="web")
    return app


app = create_app()

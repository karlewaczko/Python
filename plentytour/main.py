"""FastAPI-Anwendung: REST-API + Weboberflaeche."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import router
from .db import init_db

BASE_DIR = Path(__file__).parent
# PT_WEB_DIR erlaubt es der Einzeldatei-Ausgabe, die entpackten Assets zu nutzen.
WEB_DIR = Path(os.environ.get("PT_WEB_DIR") or (BASE_DIR / "web"))


def create_app() -> FastAPI:
    init_db()
    app = FastAPI(
        title="PlentyTour",
        version=__version__,
        description="Automatischer Vertriebs-Routenplaner mit Besuchsfrequenz-Steuerung",
    )
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index() -> HTMLResponse:
        return HTMLResponse((WEB_DIR / "templates" / "index.html").read_text(encoding="utf-8"))

    return app


app = create_app()

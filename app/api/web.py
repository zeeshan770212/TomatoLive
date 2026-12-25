"""Serves the built frontend from the same address as the API."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

DIST = Path(__file__).parents[2] / "web" / "dist"
# Listed one by one, so an unknown address is still a 404 in the standard format.
PAGES = ("", "customer", "restaurant", "rider", "ops", "demo")


def mount_web(app: FastAPI, dist: Path = DIST) -> None:
    """Does nothing if the frontend was not built: the API runs without it."""
    index = dist / "index.html"
    if not index.is_file():
        return

    def page() -> FileResponse:
        # Always checked for a new version. The hashed files it names never change.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    for name in PAGES:
        app.add_api_route(f"/{name}", page, include_in_schema=False)
        if name:
            app.add_api_route(f"/{name}/{{path:path}}", page, include_in_schema=False)
    app.mount("/assets", StaticFiles(directory=dist / "assets"))
    if (dist / "favicon.svg").is_file():
        app.add_api_route(
            "/favicon.svg", lambda: FileResponse(dist / "favicon.svg"), include_in_schema=False
        )

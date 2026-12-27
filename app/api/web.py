"""Serves the built frontend from the same address as the API."""

from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.errors import error_response

DIST = Path(__file__).parents[2] / "web" / "dist"
# Listed one by one, so an unknown address is still a 404. People get it as a page, and
# programs in the standard format.
PAGES = (
    "",
    "login",
    "restaurants",
    "checkout",
    "orders",
    "account",
    "restaurant",
    "rider",
    "ops",
)


def mount_web(app: FastAPI, dist: Path = DIST) -> None:
    """Does nothing if the frontend was not built: the API runs without it."""
    index = dist / "index.html"
    if not index.is_file():
        return

    def page() -> FileResponse:
        # Always checked for a new version. The hashed files it names never change.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    def missing(request: Request, exc: Exception) -> Response:
        wants_page = "text/html" in request.headers.get("accept", "")
        if wants_page and not request.url.path.startswith(("/api/", "/assets/")):
            return FileResponse(index, 404, headers={"Cache-Control": "no-cache"})
        return error_response(request, 404, "NOT_FOUND", "Not Found")

    app.add_exception_handler(404, missing)
    for name in PAGES:
        app.add_api_route(f"/{name}", page, methods=["GET", "HEAD"], include_in_schema=False)
        if name:
            app.add_api_route(
                f"/{name}/{{path:path}}", page, methods=["GET", "HEAD"], include_in_schema=False
            )
    app.mount("/assets", StaticFiles(directory=dist / "assets"))
    if (dist / "favicon.svg").is_file():
        app.add_api_route(
            "/favicon.svg", lambda: FileResponse(dist / "favicon.svg"), include_in_schema=False
        )

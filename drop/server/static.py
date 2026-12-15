"""Serve the built web app (Vite output) as a single-page app.

Registered last, so it can never shadow an API route. These routes skip the owner check on
purpose: the page shell holds no owner data and must load to show the "signed out" state.
"""

from pathlib import Path

from fastapi import FastAPI, Request
from starlette.responses import FileResponse, JSONResponse, Response

# The one catch-all route this module adds; the route-walk test exempts it by this name.
STATIC_ROUTE_PATH = "/{path:path}"

_IMMUTABLE = "public, max-age=31536000, immutable"
_NO_CACHE = "no-cache"

# Files at the site root that a browser must check on every use: the service worker (so an update,
# and a fix to its rules, is picked up) and the manifest. Each with its media type, set here rather
# than guessed: the platform's table may not know `.webmanifest`, and Windows' registry can map
# `.js` to text/plain, which a browser refuses for a worker.
_ROOT_FILES = {
    "sw.js": "text/javascript; charset=utf-8",
    "manifest.webmanifest": "application/manifest+json",
}


def _not_found(message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": "not_found", "message": message}}, status_code=404)


def _inside(root: Path, rel: str) -> Path | None:
    """The regular file at `rel` under `root`, or None (missing, odd, or outside `root`)."""
    if not rel or "\\" in rel or "\0" in rel or ".." in rel.split("/"):
        return None
    try:
        candidate = (root / rel).resolve()
    except (OSError, ValueError):
        return None
    if candidate.is_relative_to(root) and candidate.is_file():
        return candidate
    return None


def mount_web(app: FastAPI, web_dist: Path | None) -> None:
    if web_dist is None or not (web_dist / "index.html").is_file():
        return
    root = web_dist.resolve()
    index = root / "index.html"

    def serve(request: Request) -> Response:
        path: str = request.path_params["path"]
        if path.startswith("api/"):
            return _not_found("No such API route.")
        is_asset = path.startswith("assets/")
        file = _inside(root, path)
        if file is None:
            if is_asset:
                return Response(status_code=404)
            file = index
        root_file = path in _ROOT_FILES and file != index
        cache = _IMMUTABLE if is_asset else _NO_CACHE if file == index or root_file else None
        response = FileResponse(file, media_type=_ROOT_FILES[path] if root_file else None)
        if cache:
            response.headers["Cache-Control"] = cache
        return response

    app.router.add_route(STATIC_ROUTE_PATH, serve, methods=["GET", "HEAD"], include_in_schema=False)

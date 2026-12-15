"""API error responses: `{"error": {"code": "<snake_case>", "message": "<sentence>", ...}}`."""

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


class ApiError(Exception):
    """Raised by a handler; answered by `api_error_response`. `extra` joins `code` and `message`.
    The first three are positional-only, so `extra` may itself carry a `status` (a delivery's)."""

    def __init__(self, status: int, code: str, message: str, /, **extra: Any) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra


def api_error_response(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(
        {"error": {"code": exc.code, "message": exc.message, **exc.extra}},
        status_code=exc.status,
    )


def validation_error_response(_request: Request, _exc: Exception) -> JSONResponse:
    # FastAPI's own 422 body ({"detail": [...]}) would break the error shape every client expects.
    return JSONResponse(
        {"error": {"code": "bad_request", "message": "The request is not valid."}},
        status_code=422,
    )


def not_found() -> ApiError:
    return ApiError(404, "not_found", "There is nothing here.")

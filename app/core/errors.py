"""One error format for the whole API (architecture §4.1, RFC 6749 / 6750 style):

    {"error": "insufficient_scope", "error_description": "Requires scope: chat:write"}

Routes and dependencies raise `ApiError`; the handlers below turn it — and FastAPI's own
validation / HTTP errors — into that shape so clients only ever parse one thing.
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        error: str,
        description: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(f"{status_code} {error}: {description}")
        self.status_code = status_code
        self.error = error
        self.description = description
        self.headers = headers


def error_body(error: str, description: str, **extra: Any) -> dict[str, Any]:
    return {"error": error, "error_description": description, **extra}


_HTTP_ERROR_CODES = {
    401: "invalid_token",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
}


async def _api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(
        error_body(exc.error, exc.description), status_code=exc.status_code, headers=exc.headers
    )


async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Only loc / msg / type: FastAPI's raw errors can echo the input (maybe a password) or hold
    # objects that are not JSON-serialisable.
    details = [
        {"loc": [str(part) for part in e["loc"]], "msg": e["msg"], "type": e["type"]}
        for e in exc.errors()
    ]
    return JSONResponse(
        error_body("validation_error", "Request validation failed", details=details),
        status_code=422,
    )


async def _http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _HTTP_ERROR_CODES.get(exc.status_code, "http_error")
    description = exc.detail if isinstance(exc.detail, str) else code
    return JSONResponse(
        error_body(code, description), status_code=exc.status_code, headers=exc.headers
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)  # type: ignore[arg-type]

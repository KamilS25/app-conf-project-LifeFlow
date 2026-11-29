import logging
import re
from collections.abc import Awaitable, Callable
from time import perf_counter
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")


def request_fields(
    request: Request, request_id: str, status: int, started: float
) -> dict[str, object]:
    route = request.scope.get("route")
    path = getattr(route, "path", "unmatched")
    return {
        "request_id": request_id,
        "method": request.method,
        "path": path,
        "security_event": path.startswith("/auth/") or status in {401, 403, 429},
        "user_id": getattr(request.state, "user_id", None),
        "status_code": status,
        "duration_ms": round((perf_counter() - started) * 1000, 2),
    }


def install_request_logging(
    app: FastAPI, level: str, error_detail: str = "Internal server error"
) -> None:
    logger = structlog.wrap_logger(
        structlog.PrintLogger(),
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping()[level]
        ),
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            # Exception messages and tracebacks can contain request or DB data.
            structlog.processors.ExceptionRenderer(lambda info: info[0].__name__),
            structlog.processors.JSONRenderer(),
        ],
    )

    @app.middleware("http")
    async def log_request(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = perf_counter()
        request_id = request.headers.get(REQUEST_ID_HEADER, "")
        if not REQUEST_ID_PATTERN.fullmatch(request_id):
            request_id = uuid4().hex

        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "http_request",
                **request_fields(request, request_id, 500, started),
            )
            return JSONResponse(
                {"detail": error_detail},
                status_code=500,
                headers={"Cache-Control": "no-store", REQUEST_ID_HEADER: request_id},
            )

        response.headers[REQUEST_ID_HEADER] = request_id
        status = response.status_code
        log_level = logging.ERROR if status >= 500 else logging.INFO
        if 400 <= status < 500:
            log_level = logging.WARNING

        logger.log(
            log_level,
            "http_request",
            **request_fields(request, request_id, status, started),
        )
        return response

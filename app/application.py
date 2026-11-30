import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles

from app.account_actions import mail_delivery
from app.auth import router as auth_router
from app.availability import DatabaseHealth, LimitedBody
from app.dashboard import router as dashboard_router
from app.database import create_database_engine
from app.demo import router as demo_router
from app.finance import router as finance_router
from app.goals import router as goals_router
from app.rates import RateFeed
from app.request_logging import install_request_logging
from app.task_schemas import TaskValidationIssue, TaskValidationResponse
from app.tasks import router as tasks_router
from settings import Settings

TEAM_NAME = "LifeFlow"


def create_app(settings: Settings) -> FastAPI:
    project_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with project_path.open("rb") as project_file:
        version_number = tomllib.load(project_file)["project"]["version"]

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = create_database_engine(settings)
        application.state.database_engine = engine
        try:
            with mail_delivery(engine, settings):
                yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="LifeFlow",
        description=(
            "Личные задачи, цели, финансы и сводка LifeFlow. "
            "Регистрируйтесь или входите через `/auth`, сохраняя cookie сессии. "
            "Для изменяющих запросов к API передавайте `X-LifeFlow-Request: 1`."
        ),
        version=version_number,
        openapi_url=None if settings.app_env == "prod" else "/openapi.json",
        lifespan=lifespan,
        responses={
            400: {
                "model": TaskValidationResponse,
                "description": "Ошибка валидации или некорректный запрос. "
                "Поле detail содержит список ошибок валидации или сообщение.",
            },
            "4XX": {"description": "Ошибка запроса, зависящая от операции"},
        },
    )
    app.add_middleware(LimitedBody)
    install_request_logging(
        app, settings.log_level, error_detail="Не удалось обработать запрос"
    )
    app.state.secure_cookies = settings.app_env == "prod"
    app.state.settings = settings
    app.state.rate_feed = RateFeed()
    health = DatabaseHealth(settings)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.include_router(auth_router)
    app.include_router(tasks_router)
    app.include_router(goals_router)
    app.include_router(finance_router)
    app.include_router(dashboard_router)
    if settings.app_env == "dev":
        app.include_router(demo_router)

    static_path = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=static_path), name="static")

    @app.get("/app", tags=["System"], response_class=HTMLResponse)
    def workspace() -> FileResponse:
        """Открыть HTML рабочего пространства LifeFlow."""
        return FileResponse(
            static_path / "index.html",
            headers={
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            },
        )

    @app.get(
        "/app/config",
        tags=["System"],
        responses={
            200: {
                "content": {
                    "application/json": {
                        "example": {"demo_available": True, "email_confirmation": False}
                    }
                }
            }
        },
    )
    def workspace_config() -> dict[str, bool]:
        """Узнать, доступно ли демо и включено ли подтверждение email."""
        return {
            "demo_available": settings.app_env == "dev",
            "email_confirmation": settings.confirm_email,
        }

    @app.middleware("http")
    async def response_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith(
            ("/auth", "/tasks", "/goals", "/finance", "/dashboard")
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get(
        "/",
        tags=["System"],
        responses={
            200: {
                "content": {"application/json": {"example": {"message": "Hello World"}}}
            },
            307: {"description": "Переход на /app при запросе HTML"},
        },
    )
    async def root(request: Request):
        """Получить приветствие API. Для Accept: text/html перейти в интерфейс."""
        if "text/html" in request.headers.get("accept", ""):
            return RedirectResponse("/app", headers={"Vary": "Accept"})
        return JSONResponse({"message": "Hello World"}, headers={"Vary": "Accept"})

    @app.get(
        "/health",
        tags=["System"],
        responses={
            200: {
                "content": {
                    "application/json": {
                        "example": {"status": "healthy", "database": "ok"}
                    }
                }
            },
            503: {
                "description": "PostgreSQL не готова к запросам",
                "content": {
                    "application/json": {"example": {"detail": "Service unavailable"}}
                },
            },
        },
    )
    def health_check():
        """Проверить доступность приложения и подключение к PostgreSQL."""
        if not health.ready():
            raise HTTPException(status_code=503, detail="Service unavailable")

        return {"status": "healthy", "database": "ok"}

    @app.get(
        "/version",
        tags=["System"],
        responses={
            200: {
                "content": {
                    "application/json": {
                        "example": {"version": version_number, "team": TEAM_NAME}
                    }
                }
            }
        },
    )
    async def version():
        """Версия приложения и команда-владелец."""
        return {"version": app.version, "team": TEAM_NAME}

    return app


async def handle_validation_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = TaskValidationResponse(
        detail=[
            TaskValidationIssue(
                loc=list(error["loc"]), msg=error["msg"], type=error["type"]
            )
            for error in exc.errors()
        ]
    )
    return JSONResponse(status_code=400, content=errors.model_dump(mode="json"))

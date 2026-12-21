from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import Engine, text
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.deps import Ctx, get_ctx
from app.api.routes import router
from app.db import make_engine
from app.health import get_data_freshness
from app.schemas import Envelope


class Health(BaseModel):
    status: str
    database: bool


def create_app(engine: Engine | None = None, clock: Callable[[], datetime] | None = None) -> FastAPI:
    """App factory: tests inject an engine and a fixed clock; production builds both from settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owned = engine is None
        if owned:
            app.state.engine = make_engine()
        yield
        if owned:
            app.state.engine.dispose()

    app = FastAPI(title="TokenLedger", version="0.4.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.clock = clock or (lambda: datetime.now(UTC))
    app.include_router(router)

    @app.get("/healthz", response_model=Envelope[Health])
    def healthz(ctx: Ctx = Depends(get_ctx)):
        ctx.conn.execute(text("SELECT 1"))
        return ctx.ok(Health(status="ok", database=True))

    def _freshness(request: Request) -> dict:
        """Errors carry data_freshness too. If even that cannot be computed, say FAILED, never omit it."""
        now = request.app.state.clock()
        try:
            with request.app.state.engine.connect() as conn:
                return get_data_freshness(conn, now).model_dump(mode="json")
        except Exception:  # noqa: BLE001
            return {"as_of": now.isoformat(), "overall_status": "FAILED", "vendors": []}

    def _error(request: Request, status: int, message, detail=None) -> JSONResponse:
        body = {"error": {"status": status, "message": message}, "data_freshness": _freshness(request)}
        if detail is not None:
            body["error"]["detail"] = detail
        return JSONResponse(body, status_code=status)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return _error(request, exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return _error(request, 422, "invalid request",
                      [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()])

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        return _error(request, 500, "internal error")

    return app


app = create_app()

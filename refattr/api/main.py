"""FastAPI application factory for the attribution module."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..config import Settings, utcnow
from ..db import make_engine, make_session_factory
from ..errors import DomainError
from ..leads import LeadDirectory, StubLeadDirectory
from .routes import router

Clock = Callable[[], datetime]


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock = utcnow,
    lead_directory: LeadDirectory | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(settings.database_url)
    app = FastAPI(
        title="S6-REF-006 first-filing attribution",
        version="1.0.0",
        description=(
            "Duplicate check, concurrency guard and protection window for the "
            "first-filing attribution of the member-space platform."
        ),
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.clock = clock
    app.state.lead_directory = lead_directory or StubLeadDirectory()
    app.include_router(router)

    @app.exception_handler(DomainError)
    async def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:  # noqa: ANN001
        body: dict[str, object] = {
            "error": getattr(exc, "code", "DOMAIN_ERROR"),
            "message": getattr(exc, "message", str(exc)),
        }
        reason = getattr(exc, "reason", None)
        if reason is not None:
            body["reason"] = getattr(reason, "value", reason)
        first_reported_at = getattr(exc, "first_reported_at", None)
        if first_reported_at is not None:
            body["first_reported_at"] = first_reported_at.isoformat()
        return JSONResponse(status_code=exc.http_status, content=_jsonable(body))

    return app


def _jsonable(value: object) -> object:
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


app = create_app()

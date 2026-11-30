"""Request-scoped dependencies: tenant headers, session, clock, lead directory."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..config import Settings, utcnow
from ..leads import LeadDirectory, StubLeadDirectory


@dataclass(frozen=True)
class TenantContext:
    org_id: uuid.UUID
    site_id: uuid.UUID
    actor_id: uuid.UUID | None
    permissions: frozenset[str]

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"error": "PERMISSION_DENIED", "message": f"missing {permission}"},
            )


def tenant_context(
    x_org_id: str | None = Header(default=None),
    x_site_id: str | None = Header(default=None),
    x_actor_id: str | None = Header(default=None),
    x_permissions: str | None = Header(default=None),
) -> TenantContext:
    if not x_org_id or not x_site_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "MISSING_TENANT", "message": "X-Org-Id and X-Site-Id are required"},
        )
    try:
        org_id = uuid.UUID(x_org_id)
        site_id = uuid.UUID(x_site_id)
    except ValueError as exc:  # pragma: no cover - defensive
        raise HTTPException(status_code=400, detail={"error": "BAD_TENANT"}) from exc
    actor_id = None
    if x_actor_id:
        try:
            actor_id = uuid.UUID(x_actor_id)
        except ValueError as exc:  # pragma: no cover - defensive
            raise HTTPException(status_code=400, detail={"error": "BAD_ACTOR"}) from exc
    permissions = frozenset(p.strip() for p in (x_permissions or "").split(",") if p.strip())
    return TenantContext(
        org_id=org_id, site_id=site_id, actor_id=actor_id, permissions=permissions
    )


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_now(request: Request):  # noqa: ANN201 - clock injection point
    return request.app.state.clock()


def get_lead_directory(request: Request) -> LeadDirectory:
    return request.app.state.lead_directory


__all__ = [
    "TenantContext",
    "tenant_context",
    "get_settings",
    "get_session",
    "get_now",
    "get_lead_directory",
    "Depends",
    "utcnow",
    "StubLeadDirectory",
]

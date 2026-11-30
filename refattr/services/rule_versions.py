"""Rule-version resolution.

The ticket requires "锁定当时生效的规则版本" and "天数均从锁定的规则版本读取",
so the accepted report stores ``rule_version_id`` and every later calculation
(extension days) reads that row instead of the deployment configuration.

A tenant without any rule version yet gets version 1 with the deployment
defaults the first time it is needed; that keeps a fresh database usable without
a separate seeding step while still leaving an auditable row per tenant.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import RuleVersion


def current_rule_version(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    now: datetime,
    settings: Settings,
) -> RuleVersion:
    """The newest version effective at ``now`` for this tenant."""
    stmt = (
        select(RuleVersion)
        .where(
            RuleVersion.org_id == org_id,
            RuleVersion.deleted_at.is_(None),
            RuleVersion.effective_from <= now,
            RuleVersion.retired_at.is_(None),
        )
        .order_by(RuleVersion.version_no.desc())
        .limit(1)
        .with_for_update()
    )
    version = session.execute(stmt).scalar_one_or_none()
    if version is not None:
        return version
    version = RuleVersion(
        org_id=org_id,
        site_id=site_id,
        version_no=1,
        protection_days=settings.default_protection_days,
        extension_days=settings.default_extension_days,
        effective_from=now,
    )
    session.add(version)
    session.flush()
    return version


def add_rule_version(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    protection_days: int,
    extension_days: int,
    effective_from: datetime,
    created_by: uuid.UUID | None = None,
    retire_previous: bool = True,
    reward_rule_ref: str | None = None,
) -> RuleVersion:
    """Publish a new rule version (admin use, also used by tests)."""
    last = (
        session.execute(
            select(RuleVersion)
            .where(RuleVersion.org_id == org_id, RuleVersion.deleted_at.is_(None))
            .order_by(RuleVersion.version_no.desc())
            .limit(1)
        )
        .scalar_one_or_none()
    )
    if retire_previous and last is not None and last.retired_at is None:
        last.retired_at = effective_from
        session.flush()
    version = RuleVersion(
        org_id=org_id,
        site_id=site_id,
        version_no=(last.version_no + 1) if last is not None else 1,
        protection_days=protection_days,
        extension_days=extension_days,
        effective_from=effective_from,
        created_by=created_by,
        reward_rule_ref=reward_rule_ref,
    )
    session.add(version)
    session.flush()
    return version

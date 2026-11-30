"""Daily protection-window expiry and the one-shot 30-day extension.

``expire_due_reports`` turns accepted filings whose protection window ended into
``expired`` and releases their ``prospect_keys`` in the same transaction, so the
next filing for the same enterprise becomes the first valid one.

``extend_protection`` implements "有签约进展时员工可延长一次 30 天": one
extension per report, expressed in days taken from the *locked* rule version,
recorded in ``ref_protection_extension``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..enums import ExtensionError, ReportStatus
from ..errors import ExtensionRefused, NotFound
from ..models import ProspectKey, ProtectionExtension, Report, RuleVersion


@dataclass(frozen=True)
class ExpiryResult:
    expired_reports: list[uuid.UUID]
    released_keys: int


@dataclass(frozen=True)
class ExtensionResult:
    report_id: uuid.UUID
    protection_until: datetime
    extension_count: int
    days: int


def expire_due_reports(
    session: Session, *, now: datetime, org_id: uuid.UUID | None = None, limit: int = 500
) -> ExpiryResult:
    """Expire every unlocked-accepted report whose window ended.

    Idempotent: only ``accepted`` rows are selected, so a second run in the same
    day does nothing and already released keys are never touched again.
    """
    stmt = (
        select(Report)
        .where(
            Report.status == ReportStatus.ACCEPTED.value,
            Report.protection_until.is_not(None),
            Report.protection_until <= now,
            Report.converted_at.is_(None),
            Report.deleted_at.is_(None),
        )
        .order_by(Report.protection_until)
        .limit(limit)
    )
    if org_id is not None:
        stmt = stmt.where(Report.org_id == org_id)
    # SKIP LOCKED keeps two concurrent sweeps from working on the same rows.
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    due = list(session.execute(stmt).scalars())
    released = 0
    for report in due:
        report.status = ReportStatus.EXPIRED.value
        keys = list(
            session.execute(
                select(ProspectKey).where(
                    ProspectKey.report_id == report.id,
                    ProspectKey.is_active.is_(True),
                    ProspectKey.deleted_at.is_(None),
                )
            ).scalars()
        )
        for key in keys:
            key.is_active = False
            key.released_at = now
            released += 1
    session.flush()
    return ExpiryResult(expired_reports=[r.id for r in due], released_keys=released)


def extend_protection(
    session: Session,
    report_id: uuid.UUID,
    *,
    org_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    now: datetime,
    has_signing_progress: bool,
    note: str | None = None,
) -> ExtensionResult:
    """Extend the protection window by the locked rule version's extension days."""
    report = session.execute(
        select(Report)
        .where(
            Report.id == report_id,
            Report.org_id == org_id,
            Report.deleted_at.is_(None),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if report is None:
        raise NotFound()

    if report.status != ReportStatus.ACCEPTED.value:
        raise ExtensionRefused(ExtensionError.REPORT_NOT_ACCEPTED)
    if report.protection_until is None or report.protection_until <= now:
        raise ExtensionRefused(ExtensionError.PROTECTION_EXPIRED)
    if report.extension_count >= 1:
        raise ExtensionRefused(ExtensionError.EXTENSION_ALREADY_USED)
    if not has_signing_progress:
        raise ExtensionRefused(ExtensionError.NO_SIGNING_PROGRESS)

    # Read the locked version explicitly: the ORM identity map may still hold the
    # report from before its rule_version_id was assigned.
    version = session.get(RuleVersion, report.rule_version_id) if report.rule_version_id else None
    days = version.extension_days if version is not None else 30
    from_until = report.protection_until
    to_until = from_until + timedelta(days=days)
    report.protection_until = to_until
    report.extension_count = 1
    session.add(
        ProtectionExtension(
            org_id=report.org_id,
            site_id=report.site_id,
            report_id=report.id,
            actor_id=actor_id,
            days=days,
            from_until=from_until,
            to_until=to_until,
            note=note,
            created_by=actor_id,
        )
    )
    session.flush()
    return ExtensionResult(
        report_id=report.id,
        protection_until=to_until,
        extension_count=report.extension_count,
        days=days,
    )

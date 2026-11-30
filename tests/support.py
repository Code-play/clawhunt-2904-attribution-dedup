"""Factories and query helpers shared by the tests."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from refattr.config import Settings
from refattr.leads import StubLeadDirectory
from refattr.models import Filer, LeadStub, ProspectKey, Report
from refattr.normalize import normalize_enterprise_name
from refattr.services import build_report, decide_attribution


def make_filer(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    kind: str = "channel",
    name: str = "华东渠道一部",
    uscc: str | None = None,
    status: str = "active",
) -> Filer:
    filer = Filer(
        org_id=org_id,
        site_id=site_id,
        filer_kind=kind,
        name=name,
        uscc=uscc,
        status=status,
    )
    session.add(filer)
    session.flush()
    return filer


def make_report(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    filer: Filer,
    settings: Settings,
    enterprise_name: str = "杭州云杉智能科技有限公司",
    uscc: str | None = "91330100MA2B7XQ11K",
    phone: str | None = "13800138000",
    contact_name: str | None = "张三",
) -> Report:
    return build_report(
        session,
        org_id=org_id,
        site_id=site_id,
        filer_id=filer.id,
        enterprise_name=enterprise_name,
        uscc=uscc,
        contact_phone=phone,
        contact_name=contact_name,
        settings=settings,
        created_by=filer.created_by,
    )


def make_lead(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    name: str,
    uscc: str | None = None,
    is_member: bool = False,
    churned_at: datetime | None = None,
    last_follow_up_at: datetime | None = None,
) -> LeadStub:
    lead = LeadStub(
        org_id=org_id,
        site_id=site_id,
        enterprise_name=name,
        enterprise_name_norm=normalize_enterprise_name(name),
        uscc=uscc,
        is_member=is_member,
        churned_at=churned_at,
        last_follow_up_at=last_follow_up_at,
    )
    session.add(lead)
    session.flush()
    return lead


def decide(
    session: Session,
    report: Report,
    *,
    now: datetime,
    settings: Settings,
    lead_directory: StubLeadDirectory | None = None,
):
    return decide_attribution(
        session,
        report.id,
        now=now,
        settings=settings,
        lead_directory=lead_directory or StubLeadDirectory(),
        org_id=report.org_id,
    )


def active_keys(session: Session, *, org_id: uuid.UUID, key_type: str, key_value: str) -> int:
    return int(
        session.execute(
            select(func.count())
            .select_from(ProspectKey)
            .where(
                ProspectKey.org_id == org_id,
                ProspectKey.key_type == key_type,
                ProspectKey.key_value == key_value,
                ProspectKey.is_active.is_(True),
                ProspectKey.deleted_at.is_(None),
            )
        ).scalar_one()
    )


def accepted_reports(session: Session, *, org_id: uuid.UUID, key_value: str) -> int:
    return int(
        session.execute(
            select(func.count())
            .select_from(Report)
            .join(ProspectKey, ProspectKey.report_id == Report.id)
            .where(
                Report.org_id == org_id,
                Report.status == "accepted",
                ProspectKey.key_value == key_value,
            )
        ).scalar_one()
    )


def all_active_key_rows(session: Session, *, org_id: uuid.UUID) -> list[ProspectKey]:
    return list(
        session.execute(
            select(ProspectKey).where(
                ProspectKey.org_id == org_id,
                ProspectKey.is_active.is_(True),
                ProspectKey.deleted_at.is_(None),
            )
        ).scalars()
    )

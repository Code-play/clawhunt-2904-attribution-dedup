"""HTTP routes of the attribution module."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..enums import FilerStatus, ReasonCode, ReportStatus
from ..leads import LeadDirectory
from ..models import Filer, Report
from ..services import (
    add_rule_version,
    build_report,
    decide_attribution,
    expire_due_reports,
    extend_protection,
)
from .deps import (
    TenantContext,
    get_lead_directory,
    get_now,
    get_session,
    get_settings,
    tenant_context,
)
from .schemas import (
    DecisionView,
    ExpireView,
    ExtensionRequest,
    ExtensionView,
    FilerCreate,
    FilerView,
    ReportCreate,
    ReportView,
    RuleVersionCreate,
    RuleVersionView,
)

router = APIRouter()

PERM_CREATE = "ref.report.create"
PERM_DECIDE = "ref.report.decide"
PERM_READ = "ref.report.read"
PERM_EXTEND = "ref.report.extend"
PERM_TASK = "ref.task.run"
PERM_RULE = "ref.rule.manage"


def _report_view(report: Report) -> ReportView:
    return ReportView(
        id=report.id,
        status=report.status,
        filer_id=report.filer_id,
        enterprise_name=report.enterprise_name,
        uscc=report.uscc,
        contact_phone_masked=report.contact_phone_masked,
        reason_code=report.reason_code,
        reason=report.reason,
        first_reported_at=report.first_reported_at,
        protection_until=report.protection_until,
        extension_count=report.extension_count,
        rule_version_no=report.rule_version.version_no if report.rule_version else None,
        lead_lookup_status=report.lead_lookup_status,
        created_at=report.created_at,
        decided_at=report.decided_at,
    )


REJECTION_MESSAGES = {
    ReasonCode.REJECTED_DUPLICATE.value: "This enterprise already has an active first filing.",
    ReasonCode.REJECTED_EXISTING_CUSTOMER.value: (
        "The enterprise is already a member, a recently churned member or an active lead."
    ),
    ReasonCode.REJECTED_INVALID.value: "The filing does not satisfy the basic validation rules.",
}


def _rejection_response(decision) -> JSONResponse:
    """Wire form of a refusal: error code, message, optional reason and the
    first filing time only (never the first filer's identity)."""
    body: dict[str, object] = {
        "error": decision.reason_code,
        "message": REJECTION_MESSAGES.get(decision.reason_code, "The filing was rejected."),
    }
    if decision.reason:
        body["reason"] = decision.reason
    if decision.reason_code == ReasonCode.REJECTED_DUPLICATE.value:
        body["first_reported_at"] = (
            decision.first_reported_at.isoformat() if decision.first_reported_at else None
        )
    status_code = (
        status.HTTP_409_CONFLICT
        if decision.reason_code == ReasonCode.REJECTED_DUPLICATE.value
        else 422
    )
    return JSONResponse(status_code=status_code, content=body)


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "s6-ref-006-attribution"}


@router.post("/filers", response_model=FilerView, status_code=status.HTTP_201_CREATED)
def create_filer(
    payload: FilerCreate,
    ctx: TenantContext = Depends(tenant_context),
    session: Session = Depends(get_session),
) -> FilerView:
    ctx.require(PERM_CREATE)
    filer = Filer(
        org_id=ctx.org_id,
        site_id=ctx.site_id,
        filer_kind=payload.filer_kind,
        name=payload.name,
        uscc=payload.uscc,
        status=payload.status or FilerStatus.ACTIVE.value,
        created_by=ctx.actor_id,
    )
    session.add(filer)
    session.flush()
    return FilerView(
        id=filer.id, filer_kind=filer.filer_kind, name=filer.name, status=filer.status
    )


@router.post("/reports", response_model=ReportView, status_code=status.HTTP_201_CREATED)
def create_report(
    payload: ReportCreate,
    ctx: TenantContext = Depends(tenant_context),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ReportView:
    """Persist a filing in ``submitted`` state; deciding is a separate call."""
    ctx.require(PERM_CREATE)
    filer = session.get(Filer, payload.filer_id)
    if filer is None or filer.org_id != ctx.org_id:
        raise HTTPException(
            status_code=404, detail={"error": "FILER_NOT_FOUND", "message": "filer not found"}
        )
    report = build_report(
        session,
        org_id=ctx.org_id,
        site_id=ctx.site_id,
        filer_id=filer.id,
        enterprise_name=payload.enterprise_name,
        uscc=payload.uscc,
        contact_phone=payload.contact_phone,
        contact_name=payload.contact_name,
        settings=settings,
        created_by=ctx.actor_id,
    )
    return _report_view(report)


@router.post(
    "/reports/{report_id}/decide",
    response_model=DecisionView,
    responses={
        409: {"description": "rejected_duplicate (first filing time only)"},
        422: {"description": "rejected_invalid / rejected_existing_customer"},
    },
)
def decide(
    report_id: uuid.UUID,
    ctx: TenantContext = Depends(tenant_context),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    now=Depends(get_now),
    lead_directory: LeadDirectory = Depends(get_lead_directory),
) -> DecisionView:
    ctx.require(PERM_DECIDE)
    try:
        decision = decide_attribution(
            session,
            report_id,
            now=now,
            settings=settings,
            lead_directory=lead_directory,
            org_id=ctx.org_id,
            actor_id=ctx.actor_id,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=404, detail={"error": "REPORT_NOT_FOUND", "message": "report not found"}
        ) from exc
    if decision.status == ReportStatus.REJECTED.value:
        return _rejection_response(decision)
    return DecisionView(
        report_id=decision.report_id,
        status=decision.status,
        reason_code=decision.reason_code,
        reason=decision.reason,
        first_reported_at=decision.first_reported_at,
        protection_until=decision.protection_until,
        rule_version_no=decision.rule_version_no,
    )


@router.get("/reports/{report_id}", response_model=ReportView)
def read_report(
    report_id: uuid.UUID,
    ctx: TenantContext = Depends(tenant_context),
    session: Session = Depends(get_session),
) -> ReportView:
    ctx.require(PERM_READ)
    report = session.execute(
        select(Report).where(
            Report.id == report_id,
            Report.org_id == ctx.org_id,
            Report.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if report is None:
        raise HTTPException(
            status_code=404, detail={"error": "REPORT_NOT_FOUND", "message": "report not found"}
        )
    return _report_view(report)


@router.post("/reports/{report_id}/extend-protection", response_model=ExtensionView)
def extend(
    report_id: uuid.UUID,
    payload: ExtensionRequest,
    ctx: TenantContext = Depends(tenant_context),
    session: Session = Depends(get_session),
    now=Depends(get_now),
) -> ExtensionView:
    ctx.require(PERM_EXTEND)
    result = extend_protection(
        session,
        report_id,
        org_id=ctx.org_id,
        actor_id=ctx.actor_id,
        now=now,
        has_signing_progress=payload.has_signing_progress,
        note=payload.note,
    )
    return ExtensionView(
        report_id=result.report_id,
        protection_until=result.protection_until,
        extension_count=result.extension_count,
        days=result.days,
    )


@router.post("/tasks/expire-protection", response_model=ExpireView)
def run_expiry_task(
    ctx: TenantContext = Depends(tenant_context),
    session: Session = Depends(get_session),
    now=Depends(get_now),
) -> ExpireView:
    ctx.require(PERM_TASK)
    result = expire_due_reports(session, now=now, org_id=ctx.org_id)
    return ExpireView(
        expired=len(result.expired_reports),
        released_keys=result.released_keys,
        expired_report_ids=result.expired_reports,
    )


@router.post("/rule-versions", response_model=RuleVersionView, status_code=201)
def create_rule_version(
    payload: RuleVersionCreate,
    ctx: TenantContext = Depends(tenant_context),
    session: Session = Depends(get_session),
) -> RuleVersionView:
    ctx.require(PERM_RULE)
    version = add_rule_version(
        session,
        org_id=ctx.org_id,
        site_id=ctx.site_id,
        protection_days=payload.protection_days,
        extension_days=payload.extension_days,
        effective_from=payload.effective_from,
        created_by=ctx.actor_id,
        reward_rule_ref=payload.reward_rule_ref,
    )
    return RuleVersionView(
        id=version.id,
        version_no=version.version_no,
        protection_days=version.protection_days,
        extension_days=version.extension_days,
        effective_from=version.effective_from,
        reward_rule_ref=version.reward_rule_ref,
    )


__all__ = ["router"]

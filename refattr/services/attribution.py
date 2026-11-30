"""The attribution service: ``decide_attribution(report_id)``.

Rules (ticket scope, in this order):

1. basic validation - a USCC or a full enterprise name, plus a contact phone;
   a paused/terminated channel or a disabled referrer cannot file;
   the filing enterprise having the filer's own USCC is a self-referral
   (``rejected_invalid`` / ``SELF_REFERRAL``);
2. existing customer - the S2-CRM lead stub says member, churned member within
   12 months, or a staff follow-up within 60 days
   (``rejected_existing_customer``);
3. duplicate - any of ``uscc`` / normalised name / phone hash hits an *active*
   ``prospect_keys`` row (``rejected_duplicate``, first filing *time* only);
4. on success all keys are written in the same transaction, so the partial
   unique index on active keys lets exactly one concurrent filing through; the
   loser is converted to ``rejected_duplicate``;
5. on success ``status=accepted``, the effective rule version is locked and
   ``protection_until = accepted_at + protection_days`` from that version.

The service never reads the wall clock: ``now`` is injected so the expiry and
concurrency tests can drive time deterministically.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings
from ..enums import (
    INACTIVE_FILER_STATUSES,
    InvalidReason,
    KeyType,
    LeadLookupStatus,
    ReasonCode,
    ReportStatus,
)
from ..leads import LeadDirectory, is_existing_customer
from ..models import Filer, ProspectKey, Report, RuleVersion
from ..normalize import normalize_enterprise_name
from .rule_versions import current_rule_version

MAX_RESERVE_ATTEMPTS = 2


@dataclass(frozen=True)
class AttributionDecision:
    """The caller-visible outcome of one decision (no first-filer identity)."""

    report_id: uuid.UUID
    status: str
    reason_code: str | None = None
    reason: str | None = None
    first_reported_at: datetime | None = None
    protection_until: datetime | None = None
    rule_version_no: int | None = None
    lead_lookup_status: str | None = None
    detail: dict[str, object] = field(default_factory=dict)

    @property
    def accepted(self) -> bool:
        return self.status == ReportStatus.ACCEPTED.value


def candidate_keys(report: Report) -> list[tuple[KeyType, str]]:
    """Every dedup key this report would reserve, in a stable order.

    The order is fixed so that two concurrent filings always attempt the keys
    in the same sequence and cannot deadlock each other on PostgreSQL.
    """
    keys: list[tuple[KeyType, str]] = []
    if report.uscc:
        keys.append((KeyType.USCC, report.uscc))
    if report.enterprise_name_norm:
        keys.append((KeyType.ENTERPRISE_NAME, report.enterprise_name_norm))
    if report.contact_phone_hash:
        keys.append((KeyType.PHONE_HASH, report.contact_phone_hash))
    return keys


def find_active_key(
    session: Session, *, org_id: uuid.UUID, keys: list[tuple[KeyType, str]]
) -> Report | None:
    """The accepted report currently holding any of ``keys`` for this tenant."""
    for key_type, key_value in keys:
        stmt = (
            select(Report)
            .join(ProspectKey, ProspectKey.report_id == Report.id)
            .where(
                ProspectKey.org_id == org_id,
                ProspectKey.key_type == key_type.value,
                ProspectKey.key_value == key_value,
                ProspectKey.is_active.is_(True),
                ProspectKey.deleted_at.is_(None),
                Report.deleted_at.is_(None),
            )
            .limit(1)
        )
        holder = session.execute(stmt).scalar_one_or_none()
        if holder is not None:
            return holder
    return None


def _reserve_keys(session: Session, report: Report, keys: list[tuple[KeyType, str]]) -> bool:
    """Insert the keys inside a savepoint; ``False`` means another filing won."""
    try:
        with session.begin_nested():
            for key_type, key_value in keys:
                session.add(
                    ProspectKey(
                        org_id=report.org_id,
                        site_id=report.site_id,
                        report_id=report.id,
                        key_type=key_type.value,
                        key_value=key_value,
                        is_active=True,
                        created_by=report.created_by,
                    )
                )
            session.flush()
        return True
    except IntegrityError:
        return False


def _duplicate_decision(report: Report, holder: Report) -> AttributionDecision:
    report.status = ReportStatus.REJECTED.value
    report.reason_code = ReasonCode.REJECTED_DUPLICATE.value
    report.reason = None
    return AttributionDecision(
        report_id=report.id,
        status=report.status,
        reason_code=report.reason_code,
        first_reported_at=holder.first_reported_at,
        lead_lookup_status=report.lead_lookup_status,
    )


def _reject(report: Report, reason_code: ReasonCode, reason: str | None = None) -> AttributionDecision:
    report.status = ReportStatus.REJECTED.value
    report.reason_code = reason_code.value
    report.reason = reason
    return AttributionDecision(
        report_id=report.id,
        status=report.status,
        reason_code=report.reason_code,
        reason=report.reason,
        lead_lookup_status=report.lead_lookup_status,
    )


def _rule_version_no(session: Session, report: Report) -> int | None:
    """Version number of the locked rule row (identity map may predate the FK)."""
    if not report.rule_version_id:
        return None
    version = session.get(RuleVersion, report.rule_version_id)
    return version.version_no if version is not None else None


def _decision_from_row(session: Session, report: Report) -> AttributionDecision:
    return AttributionDecision(
        report_id=report.id,
        status=report.status,
        reason_code=report.reason_code,
        reason=report.reason,
        first_reported_at=report.first_reported_at,
        protection_until=report.protection_until,
        rule_version_no=_rule_version_no(session, report),
        lead_lookup_status=report.lead_lookup_status,
    )


def decide_attribution(
    session: Session,
    report_id: uuid.UUID,
    *,
    now: datetime,
    settings: Settings,
    lead_directory: LeadDirectory,
    org_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
) -> AttributionDecision:
    """Decide one filing.

    The caller owns the transaction: everything below commits or rolls back as
    one unit, which is what makes "keys written only when accepted" true.
    """
    stmt = select(Report).where(Report.id == report_id, Report.deleted_at.is_(None))
    if org_id is not None:
        stmt = stmt.where(Report.org_id == org_id)
    report = session.execute(stmt.with_for_update()).scalar_one_or_none()
    if report is None:
        raise LookupError(f"report {report_id} not found")

    if report.status != ReportStatus.SUBMITTED.value:
        # Idempotent: a second decide call returns the stored decision and never
        # writes keys twice.
        return _decision_from_row(session, report)

    report.decided_at = now

    filer = session.get(Filer, report.filer_id)
    # 1) basic validation
    if not report.uscc and not report.enterprise_name_norm:
        return _reject(report, ReasonCode.REJECTED_INVALID, InvalidReason.INCOMPLETE_INFO.value)
    if not report.contact_phone_hash:
        return _reject(report, ReasonCode.REJECTED_INVALID, InvalidReason.INCOMPLETE_INFO.value)
    if filer is None:
        return _reject(report, ReasonCode.REJECTED_INVALID, InvalidReason.FILER_UNKNOWN.value)
    if filer.status in INACTIVE_FILER_STATUSES:
        return _reject(report, ReasonCode.REJECTED_INVALID, InvalidReason.FILER_INACTIVE.value)
    if report.uscc and filer.uscc and report.uscc == filer.uscc:
        return _reject(report, ReasonCode.REJECTED_INVALID, InvalidReason.SELF_REFERRAL.value)

    # 2) existing customer (S2-CRM lead stub)
    lookup = lead_directory.lookup(
        session,
        org_id=report.org_id,
        uscc=report.uscc,
        name_norm=report.enterprise_name_norm,
    )
    report.lead_lookup_status = (
        LeadLookupStatus.DEGRADED.value if lookup.degraded else LeadLookupStatus.OK.value
    )
    if is_existing_customer(
        lookup.match,
        now=now,
        churn_months=settings.existing_customer_churn_months,
        follow_up_days=settings.existing_customer_follow_up_days,
    ):
        return _reject(report, ReasonCode.REJECTED_EXISTING_CUSTOMER)
    if lookup.match is None and not lookup.degraded:
        report.lead_lookup_status = LeadLookupStatus.NOT_FOUND.value

    # 3) duplicate pre-check
    keys = candidate_keys(report)
    holder = find_active_key(session, org_id=report.org_id, keys=keys)
    if holder is not None:
        return _duplicate_decision(report, holder)

    # 4) reserve every key in the same transaction; the partial unique index
    # decides which of two concurrent filings wins.
    for _attempt in range(MAX_RESERVE_ATTEMPTS):
        if _reserve_keys(session, report, keys):
            break
        holder = find_active_key(session, org_id=report.org_id, keys=keys)
        if holder is not None:
            return _duplicate_decision(report, holder)
    else:  # pragma: no cover - both attempts conflicted without a visible holder
        raise IntegrityError("prospect key reservation conflicted twice", None, None)

    # 5) accept: lock the effective rule version and derive the protection window
    version = current_rule_version(
        session, org_id=report.org_id, site_id=report.site_id, now=now, settings=settings
    )
    report.status = ReportStatus.ACCEPTED.value
    report.reason_code = None
    report.reason = None
    report.first_reported_at = now
    report.protection_until = now + timedelta(days=version.protection_days)
    report.rule_version_id = version.id

    return AttributionDecision(
        report_id=report.id,
        status=report.status,
        first_reported_at=report.first_reported_at,
        protection_until=report.protection_until,
        rule_version_no=version.version_no,
        lead_lookup_status=report.lead_lookup_status,
    )


def build_report(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    filer_id: uuid.UUID,
    enterprise_name: str,
    uscc: str | None,
    contact_phone: str | None,
    contact_name: str | None,
    settings: Settings,
    created_by: uuid.UUID | None = None,
) -> Report:
    """Persist a *submitted* report; deciding is a separate, explicit step."""
    from ..normalize import hash_phone, mask_phone, normalize_uscc

    report = Report(
        org_id=org_id,
        site_id=site_id,
        filer_id=filer_id,
        enterprise_name=enterprise_name.strip(),
        enterprise_name_norm=normalize_enterprise_name(enterprise_name),
        uscc=normalize_uscc(uscc) or None,
        contact_phone_hash=hash_phone(contact_phone, salt=settings.phone_hash_salt) or None,
        contact_phone_masked=mask_phone(contact_phone) or None,
        contact_name=contact_name,
        status=ReportStatus.SUBMITTED.value,
        created_by=created_by,
    )
    session.add(report)
    session.flush()
    return report

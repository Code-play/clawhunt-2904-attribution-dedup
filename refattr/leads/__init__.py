"""Lead-directory port (S2-CRM) and its local stub adapter.

The ticket says the existing-customer check "调用线索库接口桩" and that the
dependency may be stubbed until S2-CRM is integrated.  The port is therefore the
integration point:

* ``LeadDirectory`` - the interface the attribution service depends on;
* ``StubLeadDirectory`` - reads the ``ref_lead_stub`` table (populated by tests
  or by a CSV import);
* ``UnavailableLeadDirectory`` - what a deployment with no CRM connection uses.
  It reports ``degraded`` so the report row records that the existing-customer
  check could not run instead of silently pretending the lead is new.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import LeadStub


@dataclass(frozen=True)
class LeadMatch:
    """One lead-directory hit, already reduced to the fields the rules need."""

    is_member: bool
    member_since: datetime | None
    churned_at: datetime | None
    last_follow_up_at: datetime | None
    degraded: bool = False


@dataclass(frozen=True)
class LeadLookup:
    match: LeadMatch | None
    degraded: bool


class LeadDirectory(Protocol):
    def lookup(
        self, session: Session, *, org_id: uuid.UUID, uscc: str | None, name_norm: str
    ) -> LeadLookup: ...


class StubLeadDirectory:
    """Reads the local ``ref_lead_stub`` table (stand-in for S2-CRM)."""

    def lookup(
        self, session: Session, *, org_id: uuid.UUID, uscc: str | None, name_norm: str
    ) -> LeadLookup:
        conditions = [LeadStub.enterprise_name_norm == name_norm]
        if uscc:
            conditions.append(LeadStub.uscc == uscc)
        stmt = (
            select(LeadStub)
            .where(LeadStub.org_id == org_id, LeadStub.deleted_at.is_(None), or_(*conditions))
            .limit(1)
        )
        row = session.execute(stmt).scalar_one_or_none()
        if row is None:
            return LeadLookup(match=None, degraded=False)
        return LeadLookup(
            match=LeadMatch(
                is_member=bool(row.is_member),
                member_since=_aware(row.member_since),
                churned_at=_aware(row.churned_at),
                last_follow_up_at=_aware(row.last_follow_up_at),
            ),
            degraded=False,
        )


class UnavailableLeadDirectory:
    """No CRM connection: every lookup is reported as degraded."""

    def lookup(
        self, session: Session, *, org_id: uuid.UUID, uscc: str | None, name_norm: str
    ) -> LeadLookup:
        return LeadLookup(match=None, degraded=True)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; the rules compare against aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _months_before(moment: datetime, months: int) -> datetime:
    """Calendar-month subtraction without a date-arithmetic dependency."""
    month_index = moment.month - 1 - months
    year = moment.year + month_index // 12
    month = month_index % 12 + 1
    import calendar

    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def is_existing_customer(
    match: LeadMatch | None,
    *,
    now: datetime,
    churn_months: int = 12,
    follow_up_days: int = 60,
) -> bool:
    """The three existing-customer rules from the ticket scope.

    * an active member (在籍会员);
    * a member who churned within the last ``churn_months`` months (12 个月内退会);
    * a lead with a staff follow-up in the last ``follow_up_days`` days
      (60 天内有员工跟进记录).
    """
    if match is None:
        return False
    if match.is_member:
        return True
    if match.churned_at is not None and match.churned_at >= _months_before(now, churn_months):
        return True
    cutoff = now - timedelta(days=follow_up_days)
    return match.last_follow_up_at is not None and match.last_follow_up_at >= cutoff

"""Acceptance criterion 2: expiry releases the keys, the next filing wins.

"2. After the first filing expires, a new filing by another filer for the same
enterprise is accepted (tested)"
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from refattr.config import Settings
from refattr.models import ProspectKey, Report
from refattr.services import expire_due_reports, extend_protection

from .support import active_keys, decide, make_filer, make_report


def _accept(session, org_id, site_id, filer, settings, now, **kwargs):
    report = make_report(session, org_id=org_id, site_id=site_id, filer=filer, settings=settings, **kwargs)
    decision = decide(session, report, now=now, settings=settings)
    session.commit()
    return report, decision


@pytest.mark.acceptance
def test_expired_then_new_filer_accepted(
    session: Session,
    settings: Settings,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    clock,
) -> None:
    first_filer = make_filer(session, org_id=org_id, site_id=site_id, name="渠道甲")
    second_filer = make_filer(session, org_id=org_id, site_id=site_id, name="渠道乙", kind="referrer")
    enterprise = "杭州保护期验证有限公司"
    uscc = "91330100PROTECT01K"
    accepted_at = clock()
    first_report, decision = _accept(
        session, org_id, site_id, first_filer, settings, accepted_at,
        enterprise_name=enterprise, uscc=uscc, phone="13600000001",
    )
    assert decision.status == "accepted"
    assert first_report.protection_until == accepted_at + timedelta(days=90)
    assert first_report.first_reported_at == accepted_at

    # 91 days later the daily task releases the keys of the first filing.
    after_window = accepted_at + timedelta(days=91)
    result = expire_due_reports(session, now=after_window)
    session.commit()
    assert result.expired_reports == [first_report.id]
    assert result.released_keys == 3
    assert session.get(Report, first_report.id).status == "expired"
    assert active_keys(session, org_id=org_id, key_type="uscc", key_value=uscc) == 0

    # A new filing by another filer for the same enterprise is accepted.
    second_report, second_decision = _accept(
        session, org_id, site_id, second_filer, settings, after_window,
        enterprise_name=enterprise, uscc=uscc, phone="13600000002",
    )
    assert second_decision.status == "accepted"
    assert second_report.first_reported_at == after_window
    assert second_report.protection_until == after_window + timedelta(days=90)
    assert active_keys(session, org_id=org_id, key_type="uscc", key_value=uscc) == 1


@pytest.mark.acceptance
def test_expiry_task_is_idempotent_and_releases_each_key_once(
    session: Session,
    settings: Settings,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    clock,
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report, decision = _accept(
        session, org_id, site_id, filer, settings, clock(),
        enterprise_name="杭州幂等验证有限公司", uscc="91330100IDEM01K", phone="13600000003",
    )
    assert decision.status == "accepted"
    later = clock() + timedelta(days=120)

    first_run = expire_due_reports(session, now=later)
    session.commit()
    second_run = expire_due_reports(session, now=later)
    session.commit()

    assert len(first_run.expired_reports) == 1
    assert first_run.released_keys == 3
    assert second_run.expired_reports == []
    assert second_run.released_keys == 0
    released = list(
        session.query(ProspectKey).filter(ProspectKey.report_id == report.id).all()
    )
    assert all(not key.is_active for key in released)
    assert all(key.released_at == later for key in released)


@pytest.mark.acceptance
def test_extension_keeps_the_window_open_then_it_expires(
    session: Session,
    settings: Settings,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    clock,
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    accepted_at = clock()
    report, _ = _accept(
        session, org_id, site_id, filer, settings, accepted_at,
        enterprise_name="杭州延长验证有限公司", uscc="91330100EXTEND01K", phone="13600000004",
    )
    extension = extend_protection(
        session,
        report.id,
        org_id=org_id,
        actor_id=None,
        now=accepted_at + timedelta(days=10),
        has_signing_progress=True,
        note="客户已进入合同评审",
    )
    session.commit()
    assert extension.days == 30
    assert extension.protection_until == accepted_at + timedelta(days=120)
    assert extension.extension_count == 1

    # Inside the extended window nothing expires.
    inside = expire_due_reports(session, now=accepted_at + timedelta(days=100))
    assert inside.expired_reports == []
    # After the extended window it does.
    outside = expire_due_reports(session, now=accepted_at + timedelta(days=121))
    session.commit()
    assert outside.expired_reports == [report.id]


@pytest.mark.acceptance
def test_locked_rule_version_drives_the_window(
    session: Session,
    settings: Settings,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    clock,
) -> None:
    """A later rule version must not move an already accepted window."""
    from refattr.services import add_rule_version

    filer = make_filer(session, org_id=org_id, site_id=site_id)
    t0 = clock()
    first_report, first_decision = _accept(
        session, org_id, site_id, filer, settings, t0,
        enterprise_name="杭州版本锁定甲有限公司", uscc="91330100VER1K", phone="13600000005",
    )
    assert first_decision.rule_version_no == 1
    assert first_report.protection_until == t0 + timedelta(days=90)

    add_rule_version(
        session,
        org_id=org_id,
        site_id=site_id,
        protection_days=30,
        extension_days=45,
        effective_from=t0 + timedelta(days=1),
        reward_rule_ref="reward-rules.v3",
    )
    session.commit()

    t1 = t0 + timedelta(days=2)
    second_report, second_decision = _accept(
        session, org_id, site_id, filer, settings, t1,
        enterprise_name="杭州版本锁定乙有限公司", uscc="91330100VER2K", phone="13600000006",
    )
    assert second_decision.rule_version_no == 2
    assert second_report.protection_until == t1 + timedelta(days=30)
    # The accepted report points at the published reward-rule version it was
    # decided against ("与公开奖励规则一致").
    from refattr.models import RuleVersion

    locked = session.get(RuleVersion, second_report.rule_version_id)
    assert locked is not None and locked.reward_rule_ref == "reward-rules.v3"

    extension = extend_protection(
        session,
        second_report.id,
        org_id=org_id,
        actor_id=None,
        now=t1,
        has_signing_progress=True,
    )
    session.commit()
    # 45 comes from the locked version 2, not from the deployment default (30).
    assert extension.days == 45
    assert extension.protection_until == t1 + timedelta(days=75)

    # The first report kept its own 90-day window.
    refreshed = session.get(Report, first_report.id)
    assert refreshed.protection_until == t0 + timedelta(days=90)

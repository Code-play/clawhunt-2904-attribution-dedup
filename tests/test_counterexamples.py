"""Counterexamples: the boundary cases behind the four acceptance criteria.

Each test is one "expected failure" or edge case that a happy-path-only suite
would miss.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from refattr.config import Settings
from refattr.enums import ExtensionError
from refattr.errors import ExtensionRefused
from refattr.leads import UnavailableLeadDirectory
from refattr.models import ProspectKey, Report
from refattr.services import decide_attribution, expire_due_reports, extend_protection

from .support import active_keys, decide, make_filer, make_lead, make_report


@pytest.mark.parametrize("filer_status", ["paused", "terminated", "disabled"])
def test_inactive_filer_cannot_file(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock, filer_status: str
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id, status=filer_status)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name=f"杭州停用{filer_status}有限公司", uscc=f"91330100OFF{abs(hash(filer_status)) % 10000:04d}K",
        phone="13400000001",
    )
    decision = decide(session, report, now=clock(), settings=settings)
    session.commit()
    assert decision.status == "rejected"
    assert decision.reason_code == "rejected_invalid"
    assert decision.reason == "FILER_INACTIVE"


def test_phone_hash_alone_is_a_duplicate(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    """A different enterprise with the same contact phone hits the dedup keys."""
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    first = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州甲企业有限公司", uscc="91330100PH1K", phone="13300000001",
    )
    assert decide(session, first, now=clock(), settings=settings).status == "accepted"
    session.commit()

    second = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州乙企业有限公司", uscc="91330100PH2K", phone="13300000001",
    )
    decision = decide(session, second, now=clock(), settings=settings)
    session.commit()
    assert decision.reason_code == "rejected_duplicate"


def test_normalised_name_matches_despite_punctuation_and_full_width(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    first = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州云杉智能科技（集团）有限公司", uscc=None, phone="13200000001",
    )
    assert decide(session, first, now=clock(), settings=settings).status == "accepted"
    session.commit()

    second = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州云杉智能科技(集团)有限公司 ", uscc=None, phone="13200000002",
    )
    decision = decide(session, second, now=clock(), settings=settings)
    session.commit()
    assert decision.reason_code == "rejected_duplicate"


def test_decide_is_idempotent_and_never_writes_extra_keys(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州幂等判定有限公司", uscc="91330100IDEM02K", phone="13100000001",
    )
    first = decide(session, report, now=clock(), settings=settings)
    session.commit()
    second = decide(session, report, now=clock() + timedelta(hours=1), settings=settings)
    session.commit()

    assert first.status == "accepted"
    assert second.status == "accepted"
    assert second.protection_until == first.protection_until
    keys = list(session.query(ProspectKey).filter(ProspectKey.report_id == report.id).all())
    assert len(keys) == 3


def test_existing_customer_wins_over_duplicate(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    elif_filer = make_filer(session, org_id=org_id, site_id=site_id)
    first = make_report(
        session, org_id=org_id, site_id=site_id, filer=elif_filer, settings=settings,
        enterprise_name="杭州优先序验证有限公司", uscc="91330100PRIO01K", phone="13100000002",
    )
    assert decide(session, first, now=clock(), settings=settings).status == "accepted"
    session.commit()

    make_lead(
        session, org_id=org_id, site_id=site_id,
        name="杭州优先序验证有限公司", uscc="91330100PRIO01K", is_member=True,
    )
    second = make_report(
        session, org_id=org_id, site_id=site_id, filer=elif_filer, settings=settings,
        enterprise_name="杭州优先序验证有限公司", uscc="91330100PRIO01K", phone="13100000003",
    )
    decision = decide(session, second, now=clock(), settings=settings)
    session.commit()
    # The ticket orders the checks: existing customer is evaluated before dedup.
    assert decision.reason_code == "rejected_existing_customer"


def test_degraded_lead_directory_is_recorded_not_silently_ignored(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州降级验证有限公司", uscc="91330100DEG01K", phone="13100000004",
    )
    decision = decide_attribution(
        session,
        report.id,
        now=clock(),
        settings=settings,
        lead_directory=UnavailableLeadDirectory(),
        org_id=org_id,
    )
    session.commit()
    assert decision.status == "accepted"
    assert decision.lead_lookup_status == "degraded"
    assert session.get(Report, report.id).lead_lookup_status == "degraded"


def test_extension_refusals(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州延长拒绝有限公司", uscc="91330100EXTREF01K", phone="13100000005",
    )
    accepted_at = clock()
    assert decide(session, report, now=accepted_at, settings=settings).status == "accepted"
    session.commit()

    with pytest.raises(ExtensionRefused) as no_progress:
        extend_protection(
            session, report.id, org_id=org_id, actor_id=None,
            now=accepted_at, has_signing_progress=False,
        )
    assert no_progress.value.reason == ExtensionError.NO_SIGNING_PROGRESS
    session.rollback()

    extend_protection(
        session, report.id, org_id=org_id, actor_id=None,
        now=accepted_at, has_signing_progress=True,
    )
    session.commit()

    with pytest.raises(ExtensionRefused) as twice:
        extend_protection(
            session, report.id, org_id=org_id, actor_id=None,
            now=accepted_at + timedelta(days=1), has_signing_progress=True,
        )
    assert twice.value.reason == ExtensionError.EXTENSION_ALREADY_USED
    session.rollback()

    # Before the task runs, a window that already ended cannot be extended.
    expired_report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州过期延长有限公司", uscc="91330100EXTREF02K", phone="13100000006",
    )
    assert decide(session, expired_report, now=clock(), settings=settings).status == "accepted"
    session.commit()
    with pytest.raises(ExtensionRefused) as expired:
        extend_protection(
            session, expired_report.id, org_id=org_id, actor_id=None,
            now=expired_report.protection_until + timedelta(days=1), has_signing_progress=True,
        )
    assert expired.value.reason == ExtensionError.PROTECTION_EXPIRED


def test_expiry_only_touches_accepted_unconverted_reports(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    accepted = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州到期范围甲有限公司", uscc="91330100SCOPE01K", phone="13100000007",
    )
    converted = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州到期范围乙有限公司", uscc="91330100SCOPE02K", phone="13100000008",
    )
    submitted = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州到期范围丙有限公司", uscc="91330100SCOPE03K", phone="13100000009",
    )
    now = clock()
    assert decide(session, accepted, now=now, settings=settings).status == "accepted"
    assert decide(session, converted, now=now, settings=settings).status == "accepted"
    converted.converted_at = now + timedelta(days=1)
    session.commit()

    result = expire_due_reports(session, now=now + timedelta(days=94))
    session.commit()
    assert result.expired_reports == [accepted.id]
    assert session.get(Report, converted.id).status == "accepted"
    assert session.get(Report, submitted.id).status == "submitted"


def test_soft_deleted_report_key_is_not_matched(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    first = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州软删验证有限公司", uscc="91330100SOFT01K", phone="13100000010",
    )
    assert decide(session, first, now=clock(), settings=settings).status == "accepted"
    session.commit()

    # Soft-delete the key rows: they must stop matching.
    for key in session.query(ProspectKey).filter(ProspectKey.report_id == first.id).all():
        key.deleted_at = clock()
    session.commit()

    second = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州软删验证有限公司", uscc="91330100SOFT01K", phone="13100000011",
    )
    decision = decide(session, second, now=clock(), settings=settings)
    session.commit()
    assert decision.status == "accepted"
    assert active_keys(session, org_id=org_id, key_type="uscc", key_value="91330100SOFT01K") == 1

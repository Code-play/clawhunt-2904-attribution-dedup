"""Acceptance criterion 3: one test per rejection type, with the reason code.

"3. Each of the four rejection types - existing customer, self-referral,
incomplete information, and duplicate - has a test with the correct reason code"
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from refattr.config import Settings

from .support import decide, make_filer, make_lead, make_report


def _decide(session, report, *, now, settings):
    return decide(session, report, now=now, settings=settings)


@pytest.mark.acceptance
def test_existing_customer_reason_code(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    now = clock()

    # a) an active member
    make_lead(
        session, org_id=org_id, site_id=site_id,
        name="杭州在籍会员有限公司", uscc="91330100MEMBER01K", is_member=True,
    )
    member_report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州在籍会员有限公司", uscc="91330100MEMBER01K", phone="13500000001",
    )
    member_decision = _decide(session, member_report, now=now, settings=settings)

    # b) a member who churned three months ago (within 12 months)
    make_lead(
        session, org_id=org_id, site_id=site_id,
        name="杭州退会会员有限公司", uscc="91330100CHURN01K",
        churned_at=now - timedelta(days=90),
    )
    churned_report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州退会会员有限公司", uscc="91330100CHURN01K", phone="13500000002",
    )
    churned_decision = _decide(session, churned_report, now=now, settings=settings)

    # c) a lead with a staff follow-up ten days ago (within 60 days)
    make_lead(
        session, org_id=org_id, site_id=site_id,
        name="杭州跟进线索有限公司", uscc="91330100LEAD01K",
        last_follow_up_at=now - timedelta(days=10),
    )
    lead_report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州跟进线索有限公司", uscc="91330100LEAD01K", phone="13500000003",
    )
    lead_decision = _decide(session, lead_report, now=now, settings=settings)
    session.commit()

    for decision in (member_decision, churned_decision, lead_decision):
        assert decision.status == "rejected"
        assert decision.reason_code == "rejected_existing_customer"
        assert decision.reason is None


@pytest.mark.acceptance
def test_self_referral_reason_code(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(
        session, org_id=org_id, site_id=site_id, kind="referrer",
        name="杭州自营主体", uscc="91330100SELF01K",
    )
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州自营主体", uscc="91330100SELF01K", phone="13500000004",
    )
    decision = _decide(session, report, now=clock(), settings=settings)
    session.commit()

    assert decision.status == "rejected"
    assert decision.reason_code == "rejected_invalid"
    assert decision.reason == "SELF_REFERRAL"


@pytest.mark.acceptance
def test_incomplete_information_reason_code(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    now = clock()

    # neither a USCC nor a usable enterprise name
    nameless = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="   ", uscc=None, phone="13500000005",
    )
    nameless_decision = _decide(session, nameless, now=now, settings=settings)

    # a name but no contact phone
    phoneless = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州缺电话有限公司", uscc="91330100PHONE01K", phone="",
    )
    phoneless_decision = _decide(session, phoneless, now=now, settings=settings)
    session.commit()

    for decision in (nameless_decision, phoneless_decision):
        assert decision.status == "rejected"
        assert decision.reason_code == "rejected_invalid"
        assert decision.reason == "INCOMPLETE_INFO"


@pytest.mark.acceptance
def test_duplicate_reason_code(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    first_filer = make_filer(session, org_id=org_id, site_id=site_id, name="渠道甲")
    second_filer = make_filer(session, org_id=org_id, site_id=site_id, name="渠道乙", kind="referrer")
    now = clock()

    first = make_report(
        session, org_id=org_id, site_id=site_id, filer=first_filer, settings=settings,
        enterprise_name="杭州云杉智能科技有限公司", uscc="91330100DUP01K", phone="13500000006",
    )
    first_decision = _decide(session, first, now=now, settings=settings)
    assert first_decision.status == "accepted"
    session.commit()

    # Same enterprise, different spelling (full-width punctuation and spaces)
    # and a different contact phone: the USCC and the normalised name still hit.
    duplicate = make_report(
        session, org_id=org_id, site_id=site_id, filer=second_filer, settings=settings,
        enterprise_name=" 杭州云杉智能科技有限公司 ", uscc="91330100DUP01K", phone="13500000007",
    )
    duplicate_decision = _decide(session, duplicate, now=now + timedelta(hours=1), settings=settings)
    session.commit()

    assert duplicate_decision.status == "rejected"
    assert duplicate_decision.reason_code == "rejected_duplicate"
    assert duplicate_decision.reason is None
    assert duplicate_decision.first_reported_at == first_decision.first_reported_at

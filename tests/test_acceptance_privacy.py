"""Acceptance criterion 4: a duplicate answer does not leak the first filer.

"4. The response for a duplicate rejection does not include the identity
information of the first filer (tested)"
"""

from __future__ import annotations

import dataclasses
import json
import uuid

import pytest
from sqlalchemy.orm import Session

from refattr.config import Settings
from refattr.models import Report

from .support import decide, make_filer, make_report

# Everything the duplicate decision is allowed to carry.  The first filer's
# name, contact, phone, filer id and report id are deliberately absent.
ALLOWED_DECISION_FIELDS = {
    "report_id",
    "status",
    "reason_code",
    "reason",
    "first_reported_at",
    "protection_until",
    "rule_version_no",
    "lead_lookup_status",
    "detail",
}
IDENTITY_MARKERS = ("渠道甲", "王五", "13800001111", "91330100PRIV01K", "first_filer")


@pytest.mark.acceptance
def test_duplicate_decision_carries_no_first_filer_identity(
    session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    first_filer = make_filer(
        session, org_id=org_id, site_id=site_id, name="渠道甲", uscc="91330100FILER01K"
    )
    second_filer = make_filer(session, org_id=org_id, site_id=site_id, name="渠道乙")
    first = make_report(
        session, org_id=org_id, site_id=site_id, filer=first_filer, settings=settings,
        enterprise_name="杭州隐私验证有限公司", uscc="91330100PRIV01K",
        phone="13800001111", contact_name="王五",
    )
    accepted = decide(session, first, now=clock(), settings=settings)
    assert accepted.status == "accepted"
    session.commit()

    duplicate = make_report(
        session, org_id=org_id, site_id=site_id, filer=second_filer, settings=settings,
        enterprise_name="杭州隐私验证有限公司", uscc="91330100PRIV01K", phone="13800002222",
        contact_name="赵六",
    )
    rejected = decide(session, duplicate, now=clock(), settings=settings)
    session.commit()

    assert rejected.reason_code == "rejected_duplicate"

    # 1) The decision object only exposes the allowed fields.
    field_names = {f.name for f in dataclasses.fields(rejected)}
    assert field_names == ALLOWED_DECISION_FIELDS
    assert rejected.detail == {}
    assert rejected.first_reported_at == accepted.first_reported_at

    # 2) Its serialised form contains no first-filer identity marker.
    payload = json.dumps(rejected.__dict__ if hasattr(rejected, "__dict__") else dataclasses.asdict(rejected), default=str)
    for marker in IDENTITY_MARKERS:
        assert marker not in payload, f"duplicate decision leaked {marker!r}"

    # 3) The database row keeps only the duplicate filer's own submission; there
    #    is no column that could hold the first filer's identity.
    row = session.get(Report, duplicate.id)
    assert row is not None
    assert not hasattr(row, "first_filer_id")
    assert row.contact_phone_masked is not None
    assert "1111" not in row.contact_phone_masked  # it is the second filer's number


@pytest.mark.acceptance
def test_duplicate_api_response_is_limited_to_error_message_and_time(
    client, session: Session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    first_filer = make_filer(
        session, org_id=org_id, site_id=site_id, name="渠道甲", uscc="91330100FILER02K"
    )
    second_filer = make_filer(session, org_id=org_id, site_id=site_id, name="渠道乙")
    first = make_report(
        session, org_id=org_id, site_id=site_id, filer=first_filer, settings=settings,
        enterprise_name="杭州隐私接口验证有限公司", uscc="91330100PRIV02K",
        phone="13800003333", contact_name="王五",
    )
    session.commit()
    headers = {"X-Permissions": "ref.report.create,ref.report.read,ref.report.decide"}
    decided = client.post(f"/reports/{first.id}/decide", headers=headers)
    assert decided.status_code == 200, decided.text

    second = make_report(
        session, org_id=org_id, site_id=site_id, filer=second_filer, settings=settings,
        enterprise_name="杭州隐私接口验证有限公司", uscc="91330100PRIV02K", phone="13800004444",
        contact_name="赵六",
    )
    session.commit()

    response = client.post(f"/reports/{second.id}/decide", headers=headers)
    assert response.status_code == 409, response.text
    body = response.json()

    assert set(body) == {"error", "message", "first_reported_at"}
    assert body["error"] == "rejected_duplicate"
    from datetime import datetime

    def _parse(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    assert _parse(body["first_reported_at"]) == _parse(decided.json()["first_reported_at"])
    serialised = json.dumps(body, ensure_ascii=False)
    for marker in ("渠道甲", "王五", "3333", "91330100FILER02K"):
        assert marker not in serialised, f"duplicate response leaked {marker!r}"

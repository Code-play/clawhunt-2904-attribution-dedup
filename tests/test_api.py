"""HTTP contract tests: tenant scoping, status codes and the API wiring."""

from __future__ import annotations

import uuid
from datetime import timedelta

from refattr.config import Settings

from .support import make_filer, make_report


def _create_filer(client, name="杭州接口渠道", uscc=None, status=None):
    payload = {"filer_kind": "channel", "name": name}
    if uscc:
        payload["uscc"] = uscc
    if status:
        payload["status"] = status
    response = client.post("/filers", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _create_report(client, filer_id, *, name, uscc, phone):
    response = client.post(
        "/reports",
        json={
            "filer_id": filer_id,
            "enterprise_name": name,
            "uscc": uscc,
            "contact_phone": phone,
            "contact_name": "张三",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_health(client) -> None:
    body = client.get("/health").json()
    assert body == {"status": "ok", "service": "s6-ref-006-attribution"}


def test_missing_tenant_headers_is_rejected(app) -> None:
    from fastapi.testclient import TestClient

    with TestClient(app) as bare:
        assert bare.get("/health").status_code == 200
        assert bare.post("/filers", json={"filer_kind": "channel", "name": "x"}).status_code == 400


def test_create_decide_and_read(client, clock) -> None:
    filer = _create_filer(client)
    report = _create_report(
        client, filer["id"], name="杭州接口验证有限公司", uscc="91330100API01K", phone="13000000001"
    )
    assert report["status"] == "submitted"

    decided = client.post(f"/reports/{report['id']}/decide")
    assert decided.status_code == 200, decided.text
    body = decided.json()
    assert body["status"] == "accepted"
    assert body["rule_version_no"] == 1
    assert body["first_reported_at"] is not None

    read = client.get(f"/reports/{report['id']}")
    assert read.status_code == 200
    assert read.json()["status"] == "accepted"
    assert read.json()["protection_until"] is not None


def test_duplicate_is_409_and_invalid_is_422(client, clock) -> None:
    filer = _create_filer(client)
    first = _create_report(
        client, filer["id"], name="杭州接口重复有限公司", uscc="91330100API02K", phone="13000000002"
    )
    assert client.post(f"/reports/{first['id']}/decide").status_code == 200

    second = _create_report(
        client, filer["id"], name="杭州接口重复有限公司", uscc="91330100API02K", phone="13000000003"
    )
    duplicate = client.post(f"/reports/{second['id']}/decide")
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["error"] == "rejected_duplicate"

    incomplete = _create_report(
        client, filer["id"], name="杭州接口缺信息有限公司", uscc="91330100API03K", phone=""
    )
    invalid = client.post(f"/reports/{incomplete['id']}/decide")
    assert invalid.status_code == 422, invalid.text
    assert invalid.json()["error"] == "rejected_invalid"
    assert invalid.json()["reason"] == "INCOMPLETE_INFO"


def test_extension_and_expiry_endpoints(client, clock) -> None:
    filer = _create_filer(client)
    report = _create_report(
        client, filer["id"], name="杭州接口延长有限公司", uscc="91330100API04K", phone="13000000004"
    )
    assert client.post(f"/reports/{report['id']}/decide").status_code == 200

    refused = client.post(
        f"/reports/{report['id']}/extend-protection", json={"has_signing_progress": False}
    )
    assert refused.status_code == 409
    assert refused.json()["reason"] == "NO_SIGNING_PROGRESS"

    extended = client.post(
        f"/reports/{report['id']}/extend-protection",
        json={"has_signing_progress": True, "note": "进入合同评审"},
    )
    assert extended.status_code == 200, extended.text
    assert extended.json()["extension_count"] == 1
    assert extended.json()["days"] == 30

    clock.advance(days=121)
    expiry = client.post("/tasks/expire-protection")
    assert expiry.status_code == 200, expiry.text
    assert expiry.json()["expired"] == 1
    assert expiry.json()["released_keys"] == 3


def test_cross_tenant_isolation(client, session, settings, clock) -> None:
    filer = _create_filer(client)
    report = _create_report(
        client, filer["id"], name="杭州接口越权有限公司", uscc="91330100API05K", phone="13000000005"
    )
    other_org = {
        "X-Org-Id": str(uuid.uuid4()),
        "X-Site-Id": str(uuid.uuid4()),
        "X-Permissions": "ref.report.read,ref.report.decide",
    }
    assert client.get(f"/reports/{report['id']}", headers=other_org).status_code == 404
    assert client.post(f"/reports/{report['id']}/decide", headers=other_org).status_code == 404
    # The owner still sees it untouched.
    assert client.get(f"/reports/{report['id']}").json()["status"] == "submitted"


def test_permission_is_required(client) -> None:
    filer = _create_filer(client)
    read_only = {"X-Permissions": "ref.report.read"}
    response = client.post(
        "/reports",
        json={"filer_id": filer["id"], "enterprise_name": "杭州接口权限有限公司", "uscc": None,
              "contact_phone": "13000000006"},
        headers=read_only,
    )
    assert response.status_code == 403


def test_rule_version_endpoint(client) -> None:
    response = client.post(
        "/rule-versions",
        json={
            "protection_days": 60,
            "extension_days": 15,
            "effective_from": "2026-12-02T00:00:00+00:00",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["version_no"] == 1
    assert response.json()["protection_days"] == 60

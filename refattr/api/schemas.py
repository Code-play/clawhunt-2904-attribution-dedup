"""Pydantic schemas: the wire contract of the attribution API.

The duplicate response model is deliberately narrow - it has no field that
could carry the first filer's identity, only the first filing time.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class FilerCreate(BaseModel):
    filer_kind: str = Field(pattern="^(channel|referrer)$")
    name: str = Field(min_length=1, max_length=128)
    uscc: str | None = Field(default=None, max_length=32)
    status: str | None = Field(default=None, pattern="^(active|paused|terminated|disabled)$")


class FilerView(BaseModel):
    id: uuid.UUID
    filer_kind: str
    name: str
    status: str


class ReportCreate(BaseModel):
    filer_id: uuid.UUID
    enterprise_name: str = Field(min_length=1, max_length=256)
    uscc: str | None = Field(default=None, max_length=32)
    contact_phone: str | None = Field(default=None, max_length=32)
    contact_name: str | None = Field(default=None, max_length=64)


class ReportView(BaseModel):
    id: uuid.UUID
    status: str
    filer_id: uuid.UUID
    enterprise_name: str
    uscc: str | None
    contact_phone_masked: str | None
    reason_code: str | None = None
    reason: str | None = None
    first_reported_at: datetime | None = None
    protection_until: datetime | None = None
    extension_count: int = 0
    rule_version_no: int | None = None
    lead_lookup_status: str | None = None
    created_at: datetime
    decided_at: datetime | None = None


class DecisionView(BaseModel):
    report_id: uuid.UUID
    status: str
    reason_code: str | None = None
    reason: str | None = None
    first_reported_at: datetime | None = None
    protection_until: datetime | None = None
    rule_version_no: int | None = None


class ErrorView(BaseModel):
    error: str
    reason: str | None = None
    message: str
    first_reported_at: datetime | None = None


class ExtensionRequest(BaseModel):
    has_signing_progress: bool
    note: str | None = Field(default=None, max_length=256)


class ExtensionView(BaseModel):
    report_id: uuid.UUID
    protection_until: datetime
    extension_count: int
    days: int


class ExpireView(BaseModel):
    expired: int
    released_keys: int
    expired_report_ids: list[uuid.UUID]


class RuleVersionCreate(BaseModel):
    protection_days: int = Field(gt=0, le=3650)
    extension_days: int = Field(gt=0, le=365)
    effective_from: datetime
    reward_rule_ref: str | None = Field(default=None, max_length=64)


class RuleVersionView(BaseModel):
    id: uuid.UUID
    version_no: int
    protection_days: int
    extension_days: int
    effective_from: datetime
    reward_rule_ref: str | None = None

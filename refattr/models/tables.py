"""ORMs for the attribution module (see README for the field table)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..enums import FilerKind, FilerStatus, KeyType, LeadLookupStatus, ReportStatus
from .base import Base, TimestampMixin

STATUS_VALUES = ", ".join(f"'{s.value}'" for s in ReportStatus)
KEY_TYPE_VALUES = ", ".join(f"'{k.value}'" for k in KeyType)
FILER_STATUS_VALUES = ", ".join(f"'{s.value}'" for s in FilerStatus)
FILER_KIND_VALUES = ", ".join(f"'{k.value}'" for k in FilerKind)
LEAD_STATUS_VALUES = ", ".join(f"'{s.value}'" for s in LeadLookupStatus)


class Filer(Base, TimestampMixin):
    """A referrer or channel partner that files prospects.

    ``status`` is the "报备方不可报备" signal: paused/terminated channel and
    disabled referrer are all inactive for filing purposes.
    """

    __tablename__ = "ref_filer"

    filer_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    uscc: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=FilerStatus.ACTIVE.value)

    __table_args__ = (
        CheckConstraint(f"filer_kind IN ({FILER_KIND_VALUES})", name="filer_kind_valid"),
        CheckConstraint(f"status IN ({FILER_STATUS_VALUES})", name="filer_status_valid"),
        Index("ix_ref_filer_org_status", "org_id", "status"),
    )


class RuleVersion(Base, TimestampMixin):
    """A version of the attribution rules; the accepted report locks one row.

    ``protection_days`` / ``extension_days`` are read from the locked version,
    never from configuration at read time.
    """

    __tablename__ = "ref_rule_version"

    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    protection_days: Mapped[int] = mapped_column(Integer, nullable=False, default=90)
    extension_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Reference to the published reward-rule version this attribution version is
    # aligned with ("与公开奖励规则一致"). Filled by the operator when publishing;
    # the decision itself only depends on the version number and the day counts.
    reward_rule_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("org_id", "version_no", name="uq_ref_rule_version_org_id_version_no"),
        CheckConstraint("protection_days > 0", name="protection_days_positive"),
        CheckConstraint("extension_days > 0", name="extension_days_positive"),
    )


class Report(Base, TimestampMixin):
    """A first-filing report (报备单) and its decision."""

    __tablename__ = "ref_report"

    filer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ref_filer.id", name="fk_ref_report_filer_id"), nullable=False
    )
    enterprise_name: Mapped[str] = mapped_column(String(256), nullable=False)
    enterprise_name_norm: Mapped[str] = mapped_column(String(256), nullable=False)
    uscc: Mapped[str | None] = mapped_column(String(32), nullable=True)
    contact_phone_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact_phone_masked: Mapped[str | None] = mapped_column(String(32), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ReportStatus.SUBMITTED.value
    )
    reason_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lead_lookup_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_reported_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    protection_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    rule_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ref_rule_version.id", name="fk_ref_report_rule_version_id"), nullable=True
    )
    extension_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    converted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    filer: Mapped[Filer] = relationship(lazy="selectin")
    rule_version: Mapped[RuleVersion | None] = relationship(lazy="selectin")

    __table_args__ = (
        CheckConstraint(f"status IN ({STATUS_VALUES})", name="status_valid"),
        CheckConstraint(
            "reason_code IS NULL OR reason_code IN "
            "('rejected_invalid','rejected_existing_customer','rejected_duplicate')",
            name="reason_code_valid",
        ),
        CheckConstraint(
            f"lead_lookup_status IS NULL OR lead_lookup_status IN ({LEAD_STATUS_VALUES})",
            name="lead_lookup_status_valid",
        ),
        CheckConstraint(
            "status <> 'accepted' OR (first_reported_at IS NOT NULL "
            "AND protection_until IS NOT NULL AND rule_version_id IS NOT NULL)",
            name="accepted_has_protection",
        ),
        Index("ix_ref_report_org_uscc", "org_id", "uscc"),
        Index("ix_ref_report_org_name", "org_id", "enterprise_name_norm"),
        Index("ix_ref_report_org_phone", "org_id", "contact_phone_hash"),
        Index("ix_ref_report_org_status", "org_id", "status"),
        Index("ix_ref_report_org_protection", "org_id", "status", "protection_until"),
    )


class ProspectKey(Base, TimestampMixin):
    """A dedup key held by an accepted (or previously accepted) filing.

    Exactly one *active* row may exist per ``(org_id, key_type, key_value)``.
    That partial unique index is the concurrency guarantee: two simultaneous
    filings for the same enterprise both try to insert the same key inside
    their own transaction and the database lets only one commit through.
    """

    __tablename__ = "ref_prospect_key"

    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ref_report.id", name="fk_ref_prospect_key_report_id"), nullable=False
    )
    key_type: Mapped[str] = mapped_column(String(24), nullable=False)
    key_value: Mapped[str] = mapped_column(String(256), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(f"key_type IN ({KEY_TYPE_VALUES})", name="key_type_valid"),
        Index(
            "ux_ref_prospect_key_active",
            "org_id",
            "key_type",
            "key_value",
            unique=True,
            postgresql_where=text("is_active AND deleted_at IS NULL"),
            sqlite_where=text("is_active = 1 AND deleted_at IS NULL"),
        ),
        Index("ix_ref_prospect_key_report", "report_id"),
    )


class ProtectionExtension(Base, TimestampMixin):
    """Audit row for the single 30-day protection extension."""

    __tablename__ = "ref_protection_extension"

    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ref_report.id", name="fk_ref_protection_extension_report_id"), nullable=False
    )
    # The actor is a staff account from the surrounding CRM, not a filer, so no
    # foreign key is declared here.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    from_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    to_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    note: Mapped[str | None] = mapped_column(String(256), nullable=True)

    __table_args__ = (
        CheckConstraint("days > 0", name="extension_days_positive"),
        Index("ix_ref_protection_extension_report", "report_id"),
    )


class LeadStub(Base, TimestampMixin):
    """Local stand-in for the S2-CRM lead directory interface.

    The real integration point is ``refattr.leads.LeadDirectory``; this table is
    what the stub adapter reads so that the lead checks are executable without
    the CRM.  README documents the field mapping.
    """

    __tablename__ = "ref_lead_stub"

    uscc: Mapped[str | None] = mapped_column(String(32), nullable=True)
    enterprise_name: Mapped[str] = mapped_column(String(256), nullable=False)
    enterprise_name_norm: Mapped[str] = mapped_column(String(256), nullable=False)
    is_member: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    member_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    churned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_follow_up_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    owner_staff_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    __table_args__ = (
        Index("ix_ref_lead_stub_org_uscc", "org_id", "uscc"),
        Index("ix_ref_lead_stub_org_name", "org_id", "enterprise_name_norm"),
    )

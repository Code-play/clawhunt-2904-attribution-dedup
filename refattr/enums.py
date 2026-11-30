"""Controlled vocabularies for the attribution module.

Every value that reaches the database or a response body lives here so that the
CHECK constraints, the migration and the tests share one definition.
"""

from __future__ import annotations

from enum import StrEnum


class ReportStatus(StrEnum):
    SUBMITTED = "submitted"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ReasonCode(StrEnum):
    """Top-level rejection code returned to the caller."""

    REJECTED_INVALID = "rejected_invalid"
    REJECTED_EXISTING_CUSTOMER = "rejected_existing_customer"
    REJECTED_DUPLICATE = "rejected_duplicate"


class InvalidReason(StrEnum):
    """Sub-reason of ``rejected_invalid`` (the ticket names SELF_REFERRAL)."""

    SELF_REFERRAL = "SELF_REFERRAL"
    INCOMPLETE_INFO = "INCOMPLETE_INFO"
    FILER_INACTIVE = "FILER_INACTIVE"
    FILER_UNKNOWN = "FILER_UNKNOWN"


class KeyType(StrEnum):
    USCC = "uscc"
    ENTERPRISE_NAME = "enterprise_name"
    PHONE_HASH = "phone_hash"


class FilerKind(StrEnum):
    CHANNEL = "channel"
    REFERRER = "referrer"


class FilerStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    TERMINATED = "terminated"
    DISABLED = "disabled"


INACTIVE_FILER_STATUSES = frozenset(
    {FilerStatus.PAUSED, FilerStatus.TERMINATED, FilerStatus.DISABLED}
)


class LeadLookupStatus(StrEnum):
    """How the S2-CRM lead-directory stub answered during a decision."""

    OK = "ok"
    NOT_FOUND = "not_found"
    DEGRADED = "degraded"


class ExtensionError(StrEnum):
    REPORT_NOT_FOUND = "REPORT_NOT_FOUND"
    REPORT_NOT_ACCEPTED = "REPORT_NOT_ACCEPTED"
    PROTECTION_EXPIRED = "PROTECTION_EXPIRED"
    EXTENSION_ALREADY_USED = "EXTENSION_ALREADY_USED"
    NO_SIGNING_PROGRESS = "NO_SIGNING_PROGRESS"

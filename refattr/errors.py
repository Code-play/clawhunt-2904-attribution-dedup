"""Domain errors translated to HTTP status codes by the API layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .enums import ExtensionError, InvalidReason, ReasonCode


class DomainError(Exception):
    """Base class: carries the wire representation of a refusal."""

    http_status = 422
    code = "DOMAIN_ERROR"

    def __init__(self, message: str = "", **detail: object) -> None:
        super().__init__(message or self.code)
        self.message = message
        self.detail = detail


@dataclass
class DuplicateRejection(DomainError):
    """A duplicate filing.

    HTTP 409, and deliberately only carries the first filing *time*: the first
    filer's identity must not appear in a duplicate response.
    """

    first_reported_at: datetime | None = None
    http_status = 409
    code = ReasonCode.REJECTED_DUPLICATE.value
    message: str = "This enterprise already has an active first filing."
    detail: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)


@dataclass
class InvalidRejection(DomainError):
    """A filing refused by the basic validation rules (HTTP 422)."""

    reason: InvalidReason = InvalidReason.INCOMPLETE_INFO
    http_status = 422
    code = ReasonCode.REJECTED_INVALID.value
    message: str = "The filing does not satisfy the basic validation rules."
    detail: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)


class ExistingCustomerRejection(DomainError):
    http_status = 422
    code = ReasonCode.REJECTED_EXISTING_CUSTOMER.value
    message = "The enterprise is already a member, a recent churned member or an active lead."


@dataclass
class ExtensionRefused(DomainError):
    reason: ExtensionError = ExtensionError.REPORT_NOT_ACCEPTED
    http_status = 409
    code = "PROTECTION_EXTENSION_REFUSED"
    message: str = "The protection window cannot be extended."

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)


class NotFound(DomainError):
    http_status = 404
    code = "NOT_FOUND"
    message = "Not found."

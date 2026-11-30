"""Domain errors translated to HTTP status codes by the API layer.

The attribution service itself returns decisions (it must persist them), so only
the refusals that abort a request without a decision use exceptions: extension
refusals and a missing report.
"""

from __future__ import annotations

from dataclasses import dataclass

from .enums import ExtensionError


class DomainError(Exception):
    """Base class: carries the wire representation of a refusal."""

    http_status = 422
    code = "DOMAIN_ERROR"

    def __init__(self, message: str = "", **detail: object) -> None:
        super().__init__(message or self.code)
        self.message = message
        self.detail = detail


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

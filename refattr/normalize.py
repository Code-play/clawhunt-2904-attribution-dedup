"""Normalisation helpers shared by the dupe check, the lead stub and the tests.

The ticket is explicit about what participates in the duplicate check: the
unified social credit code (``uscc``), the *normalised* enterprise name and the
phone-number hash.  Normalisation therefore has to be a pure, documented
function: two spellings of the same enterprise must produce the same key, and
two different enterprises must not.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata

# Punctuation that carries no identity in a Chinese enterprise name.  Full-width
# and ASCII variants are both removed after NFKC, which already folds most of
# them together.
_NAME_NOISE = re.compile(r"[\s\u200b-\u200d\u2060\ufeff()（）〔〕【】\[\]{}<>《》〈〉·•.,，。、;；:：!！?？\"'“”‘’`~\-—_/\\|+&*#@]+")
_DIGITS = re.compile(r"\D+")


def normalize_enterprise_name(raw: str | None) -> str:
    """Fold an enterprise name to its comparison form.

    Steps: NFKC (full-width to half-width), strip zero-width/control
    characters, drop punctuation and whitespace, lower-case latin letters.
    The empty string means "no usable name".
    """
    if not raw:
        return ""
    text = unicodedata.normalize("NFKC", str(raw))
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    text = _NAME_NOISE.sub("", text)
    return text.lower()


def normalize_uscc(raw: str | None) -> str:
    """Upper-case, punctuation-free form of a unified social credit code."""
    if not raw:
        return ""
    text = unicodedata.normalize("NFKC", str(raw))
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    return _NAME_NOISE.sub("", text).upper()


def normalize_phone(raw: str | None) -> str:
    """Digits of a contact phone (country/area prefixes are kept as dialled)."""
    if not raw:
        return ""
    return _DIGITS.sub("", unicodedata.normalize("NFKC", str(raw)))


def hash_phone(raw: str | None, *, salt: str) -> str:
    """Keyed hash of the contact phone.

    The plaintext number is never stored: the report row keeps only this digest
    and a masked display form, so a duplicate response cannot leak a phone
    number even if the response model changes.
    """
    digits = normalize_phone(raw)
    if not digits:
        return ""
    return hmac.new(salt.encode("utf-8"), digits.encode("utf-8"), hashlib.sha256).hexdigest()


def mask_phone(raw: str | None) -> str:
    """Display form kept on the report row for staff (``138****8000``)."""
    digits = normalize_phone(raw)
    if len(digits) < 7:
        return "*" * len(digits)
    return f"{digits[:3]}{'*' * (len(digits) - 7)}{digits[-4:]}"

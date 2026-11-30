"""Runtime configuration, read from environment variables only.

The platform convention for this project is "配置与密钥只从环境变量读取", so this
module is the single place that touches ``os.environ``.  Nothing else in the
package reads the environment directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone

DEFAULT_DATABASE_URL = "postgresql+psycopg://refattr:refattr_local_dev@127.0.0.1:55434/refattr"
# The phone hash is an HMAC key.  A deployment must set REF_PHONE_HASH_SALT; the
# development fallback is stable so that re-running the test suite is
# deterministic.  The salt is never persisted next to the hash.
DEVELOPMENT_PHONE_SALT = "refattr-development-salt-do-not-use-in-production"


@dataclass(frozen=True)
class Settings:
    database_url: str = DEFAULT_DATABASE_URL
    phone_hash_salt: str = DEVELOPMENT_PHONE_SALT
    default_protection_days: int = 90
    default_extension_days: int = 30
    existing_customer_churn_months: int = 12
    existing_customer_follow_up_days: int = 60

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL),
            phone_hash_salt=os.getenv("REF_PHONE_HASH_SALT", DEVELOPMENT_PHONE_SALT),
            default_protection_days=int(os.getenv("REF_DEFAULT_PROTECTION_DAYS", "90")),
            default_extension_days=int(os.getenv("REF_DEFAULT_EXTENSION_DAYS", "30")),
            existing_customer_churn_months=int(os.getenv("REF_CHURN_MONTHS", "12")),
            existing_customer_follow_up_days=int(os.getenv("REF_FOLLOW_UP_DAYS", "60")),
        )


def utcnow() -> datetime:
    """Timezone-aware UTC clock used by the API layer."""
    return datetime.now(timezone.utc)

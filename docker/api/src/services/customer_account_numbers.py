"""The account numbers on a customer record (migration 66): one definition of
the field names and of the input rules, shared by create and update
(routers/customers.py) and by the tenant denylist (tenant_redaction.py).

Staff only, and never logged. The rules match the CHECKs in
docker/postgres/init/66_customer_account_numbers.sql, so a bad value is
refused here with a plain message and never reaches the database.

Pure functions: no DB, no FastAPI.
"""
from __future__ import annotations

import re
from typing import Any, Optional

#: The five columns, in response order. TED expects exactly these keys.
ACCOUNT_NUMBER_FIELDS: tuple[str, ...] = (
    "macnum",
    "parent_macnum",
    "salesforce_account_id",
    "connectwise_account_number",
    "connectwise_company_id",
)

#: The same columns as a SQL SELECT / RETURNING fragment (constants only).
ACCOUNT_NUMBER_COLUMNS_SQL = ", ".join(ACCOUNT_NUMBER_FIELDS)

_MACNUM_FIELDS = ("macnum", "parent_macnum")
_MACNUM_RE = re.compile(r"[0-9]{1,8}")
_SALESFORCE_ID_RE = re.compile(r"[0-9A-Za-z]{18}")
CONNECTWISE_MAX_CHARS = 64


def normalize_account_number(field: str, value: Any) -> Optional[str]:
    """The value to store for ``field``, or None to clear it.

    null, "" and only-spaces clear. Outer spaces are trimmed; a MACNUM is then
    padded to 8 digits. Raises ValueError with a message that names the field
    and never repeats the value.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        # A JSON number has already lost its leading zeros.
        raise ValueError(f"{field} must be a string or null")
    value = value.strip()
    if not value:
        return None

    if field in _MACNUM_FIELDS:
        if not _MACNUM_RE.fullmatch(value) or not value.strip("0"):
            raise ValueError(f"{field} must be 1 to 8 digits and not all zeros")
        return value.zfill(8)

    if field == "salesforce_account_id":
        if not _SALESFORCE_ID_RE.fullmatch(value):
            raise ValueError(f"{field} must be exactly 18 letters or digits")
        return value

    if len(value) > CONNECTWISE_MAX_CHARS:
        raise ValueError(f"{field} must be at most {CONNECTWISE_MAX_CHARS} characters")
    # PostgreSQL text cannot hold NUL or an unpaired surrogate (valid JSON
    # escapes, both of them): refuse here instead of a 500 from the driver.
    if any(ch == "\x00" or "\ud800" <= ch <= "\udfff" for ch in value):
        raise ValueError(f"{field} contains a character that cannot be stored")
    return value

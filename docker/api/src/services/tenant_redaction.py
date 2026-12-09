"""Tenant redaction — what a CUSTOMER (non-admin) caller may see of a call.

Contract C6 (docs/UNIFIED_REMEDIATION_CONTRACTS.md): tenant responses never
contain ``carrier_cost``, ``margin``, ``rate_per_min``, ``total_cost``,
``carrier_used``, ``network_addr``, ``freeswitch_node``, ``fraud_score``.
Platform admins keep the full shapes.

Ported from the production branch's ``services/tenant_redaction.py`` and
reduced to this branch's contract. Two layers, as there:

  1. SQL — a tenant query selects only :func:`tenant_cdr_columns` (the
     sensitive columns are not even read for a tenant request).
  2. Response — every tenant row passes through :func:`redact_cdr_row` /
     :func:`redact_summary_row`, which drop every forbidden key. A column added
     to a SELECT later (or a ``SELECT *`` regression) is still stripped if it is
     on the forbidden list.

Per product (docs/PV_FOUNDATION_CONTRACT.md K8, owner decision 2): on a
Programmable Voice call (``product_type = 'api'``) the customer also sees what
THEY were charged, under names of its own: ``price``, ``price_unit``,
``billed_seconds`` and their sell rate ``price_per_minute``. The forbidden
keys stay forbidden there too (the customer-facing values are separate
columns of the tenant query, not the internal ones let through), and rows of
every other product are redacted exactly as before.

Everything here is a pure function (no DB, no FastAPI) so it is unit-testable.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

#: The keys the contract names.
CONTRACT_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "carrier_cost", "margin", "rate_per_min", "total_cost",
    "carrier_used", "network_addr", "freeswitch_node", "fraud_score",
})

#: Keys that must NEVER appear in a tenant CDR-shaped response: the contract's
#: eight plus their direct siblings (fraud flags, the internal routing grade,
#: the SBC identity, the peer user agent, rating state).
FORBIDDEN_TENANT_CDR_KEYS: frozenset[str] = CONTRACT_FORBIDDEN_KEYS | frozenset({
    "fraud_flags", "traffic_grade", "sbc_id", "sip_user_agent", "rated_at",
    "destination_prefix",
})

#: Aggregate keys a tenant summary row must not carry.
FORBIDDEN_TENANT_SUMMARY_KEYS: frozenset[str] = frozenset({
    "total_cost", "carrier_cost", "margin",
})

#: Customer-record keys a tenant must never receive.
FORBIDDEN_TENANT_CUSTOMER_KEYS: frozenset[str] = frozenset({
    "traffic_grade", "fraud_score", "fraud_flags", "daily_limit", "cpm_limit",
})

#: The product whose customers see the price of their own calls.
PRICED_PRODUCT = "api"

#: What the customer of a Programmable Voice call sees in addition.
API_PRICE_KEYS: frozenset[str] = frozenset({
    "price", "price_unit", "billed_seconds", "price_per_minute",
})

#: The SQL a tenant query selects for those keys: NULL on every other
#: product's rows and on a call that is not rated yet.
_PRICED = f"product_type = '{PRICED_PRODUCT}' AND rated_at IS NOT NULL"
TENANT_PRICE_SELECT: tuple[str, ...] = (
    f"CASE WHEN {_PRICED} THEN total_cost END AS price",
    f"CASE WHEN {_PRICED} THEN 'USD' END AS price_unit",
    f"CASE WHEN {_PRICED} THEN billable_ms / 1000 END AS billed_seconds",
    f"CASE WHEN {_PRICED} THEN rate_per_min END AS price_per_minute",
)

STAFF_ROLES: frozenset[str] = frozenset({"admin"})


def is_staff(user: Mapping[str, Any]) -> bool:
    """True for platform admins (full internal shapes)."""
    return user.get("role") in STAFF_ROLES


def tenant_cdr_columns(columns: Iterable[str]) -> list[str]:
    """SQL layer: the subset of ``columns`` a tenant query may SELECT."""
    return [c for c in columns if c not in FORBIDDEN_TENANT_CDR_KEYS]


def tenant_cdr_select(columns: Iterable[str]) -> list[str]:
    """SQL layer: what a tenant query SELECTs — :func:`tenant_cdr_columns`
    plus the price of the customer's own Programmable Voice calls."""
    return [*tenant_cdr_columns(columns), *TENANT_PRICE_SELECT]


def redact_cdr_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Tenant CDR row -> response dict with every forbidden key removed.

    A Programmable Voice row keeps :data:`API_PRICE_KEYS`; a row of any other
    product never carries them."""
    data = dict(row)
    forbidden = FORBIDDEN_TENANT_CDR_KEYS
    if data.get("product_type") != PRICED_PRODUCT:
        forbidden = forbidden | API_PRICE_KEYS
    return {k: v for k, v in data.items() if k not in forbidden}


def redact_summary_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Tenant CDR summary row with the money aggregates removed."""
    return {k: v for k, v in dict(row).items()
            if k not in FORBIDDEN_TENANT_SUMMARY_KEYS
            and k not in FORBIDDEN_TENANT_CDR_KEYS}


def redact_customer_fields(obj: Mapping[str, Any]) -> dict[str, Any]:
    """Tenant view of a customer-JOINED object (e.g. an API number row that
    carries the customer's ``traffic_grade``): drop the forbidden keys."""
    return {k: v for k, v in dict(obj).items()
            if k not in FORBIDDEN_TENANT_CUSTOMER_KEYS}

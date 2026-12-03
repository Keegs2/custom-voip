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

STAFF_ROLES: frozenset[str] = frozenset({"admin"})


def is_staff(user: Mapping[str, Any]) -> bool:
    """True for platform admins (full internal shapes)."""
    return user.get("role") in STAFF_ROLES


def tenant_cdr_columns(columns: Iterable[str]) -> list[str]:
    """SQL layer: the subset of ``columns`` a tenant query may SELECT."""
    return [c for c in columns if c not in FORBIDDEN_TENANT_CDR_KEYS]


def redact_cdr_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Tenant CDR row -> response dict with every forbidden key removed."""
    return {k: v for k, v in dict(row).items() if k not in FORBIDDEN_TENANT_CDR_KEYS}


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

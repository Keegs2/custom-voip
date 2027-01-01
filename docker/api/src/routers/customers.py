"""Customer management endpoints."""
import logging
from decimal import Decimal

import asyncpg
from fastapi import APIRouter, HTTPException, Depends
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, field_validator
from typing import Optional
from config import API_CALLING_RETIRED_MESSAGE, api_calling_enabled
from db import database as db
from auth.dependencies import get_current_user, get_support_read_filter, require_admin
from services import customer_numbers as cn
from services import tenant_redaction as tr
from services.customer_account_numbers import (
    ACCOUNT_NUMBER_COLUMNS_SQL,
    ACCOUNT_NUMBER_FIELDS,
    normalize_account_number,
)
from services.voicemail.mailboxes import voicemail_schema_present

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# Billing estimate config
# ---------------------------------------------------------------------------
# This platform does NOT do real billing. CDRs are exported to an external
# system (Equinox) which rates and invoices. The "billing estimate" below is a
# READ-ONLY, best-effort projection of monthly recurring charges (MRC) only —
# it never touches CDRs, rate_cdr(), the rates deck, or tier writes.
#
# Pricing model (see docker/postgres/init/07_cps_tiers.sql):
#   - RCF:   flat per-line MRC; a "line" = one row in rcf_numbers for the customer.
#   - Trunk: cps_tiers.monthly_fee (via customers.trunk_tier_id) — a bundled
#            "standard tier" whose fee already includes cps_tiers.call_paths
#            concurrent call paths — PLUS any add-on call-path packages the trunks
#            carry (sip_trunks.call_path_package_id -> call_path_packages.monthly_fee,
#            summed across the customer's trunks) that stack on top of the bundle.
#   - API:   cps_tiers.monthly_fee (via customers.api_tier_id). API Calling is
#            RETIRED (config.api_calling_enabled) — while off, NO api line is
#            emitted for any account_type (hybrid now means RCF + SIP Trunking).
#   - Voicemail: NO line (decision D5 / owner decision O1 — v1 has no
#            voicemail pricing; rate_cdr() rates voicemail CDRs to zero).
RCF_LINE_MRC = Decimal("5.00")
VOICEMAIL_BOX_MRC = Decimal("2.00")  # PLACEHOLDER — unused while D5 stands

_BILLING_DISCLAIMER = (
    "Estimated monthly recurring charges. "
    "Official invoicing is handled by your provider."
)


def _money(value) -> float:
    """Coerce a Decimal / numeric / None money value to a plain float."""
    if value is None:
        return 0.0
    return float(value)


async def compute_billing_estimate(conn, customer_id: int) -> dict:
    """Compute a READ-ONLY estimated monthly bill for one customer.

    MRC only — no usage/CDR charges. Only the line items relevant to the
    customer's ``account_type`` are included:
      - rcf            -> RCF line
      - trunk/hybrid   -> SIP Trunking line (CPS tier + call paths)
      - api/hybrid     -> API Calling line (CPS tier) — ONLY when
                          API_CALLING_ENABLED; retired (off) => omitted

    ``conn`` is a live asyncpg connection (pool-acquired by the caller) so the
    whole estimate reads from a single connection. All money is returned as
    ``float``; all params carry explicit ``::type`` casts for asyncpg/PgBouncer.
    """
    row = await conn.fetchrow(
        "SELECT account_type FROM customers WHERE id = $1::int",
        customer_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    account_type = row["account_type"]

    line_items: list[dict] = []
    total = Decimal("0")

    # --- RCF -----------------------------------------------------------------
    # RCF numbers can be provisioned on ANY account_type (e.g. a hybrid customer
    # that also owns RCF numbers), so drive the line item off the ACTUAL
    # provisioned line count — not the account_type label. Always run the COUNT;
    # include the line when the customer has RCF numbers, OR when the account is
    # pure-RCF (so a 0-line RCF account still shows an RCF line).
    line_row = await conn.fetchrow(
        "SELECT COUNT(*)::int AS n FROM rcf_numbers WHERE customer_id = $1::int",
        customer_id,
    )
    lines = line_row["n"]
    if lines > 0 or account_type == "rcf":
        subtotal = RCF_LINE_MRC * lines
        total += subtotal
        line_items.append({
            "product": "rcf",
            "label": "Remote Call Forwarding",
            "qty": lines,
            "unit": "line",
            "unit_price": _money(RCF_LINE_MRC),
            "subtotal": _money(subtotal),
        })

    # --- SIP Trunking --------------------------------------------------------
    if account_type in ("trunk", "hybrid"):
        # CPS tier MRC via customers.trunk_tier_id -> cps_tiers.monthly_fee.
        # Trunk tiers now BUNDLE a block of call paths (cps_tiers.call_paths); the
        # tier fee already includes that bundle. Add-on packages stack on top.
        tier_row = await conn.fetchrow(
            """
            SELECT t.name AS name, t.monthly_fee AS monthly_fee,
                   t.call_paths AS call_paths
            FROM customers c
            LEFT JOIN cps_tiers t ON c.trunk_tier_id = t.id
            WHERE c.id = $1::int
            """,
            customer_id,
        )
        tier_name = tier_row["name"] if tier_row and tier_row["name"] else "none"
        tier_fee = Decimal(str(tier_row["monthly_fee"])) if tier_row and tier_row["monthly_fee"] is not None else Decimal("0")
        tier_call_paths = tier_row["call_paths"] if tier_row and tier_row["call_paths"] is not None else 0

        # Call-path MRC: each trunk carries its own package FK
        # (sip_trunks.call_path_package_id -> call_path_packages.monthly_fee).
        # Sum the package fees across all of the customer's trunks, and total
        # the concurrent call paths those packages provide.
        cp_row = await conn.fetchrow(
            """
            SELECT COALESCE(SUM(p.monthly_fee), 0) AS fee,
                   COALESCE(SUM(p.call_paths), 0)::int AS paths
            FROM sip_trunks s
            JOIN call_path_packages p ON s.call_path_package_id = p.id
            WHERE s.customer_id = $1::int
            """,
            customer_id,
        )
        cp_fee = Decimal(str(cp_row["fee"])) if cp_row and cp_row["fee"] is not None else Decimal("0")
        cp_paths = cp_row["paths"] if cp_row and cp_row["paths"] is not None else 0

        subtotal = tier_fee + cp_fee
        total += subtotal
        line_items.append({
            "product": "trunk",
            "label": "SIP Trunking",
            "subtotal": _money(subtotal),
            "components": [
                {"label": f"CPS tier — {tier_name} (incl. {tier_call_paths} paths)", "amount": _money(tier_fee)},
                {"label": f"Add-on call paths ({cp_paths})", "amount": _money(cp_fee)},
            ],
        })

    # --- API Calling (RETIRED — only while API_CALLING_ENABLED) -------------
    # Granite Telephony (primary prod customer) is hybrid; with the product
    # retired its estimate must not carry an "API Calling" tier-fee line.
    if account_type in ("api", "hybrid") and api_calling_enabled():
        tier_row = await conn.fetchrow(
            """
            SELECT t.name AS name, t.monthly_fee AS monthly_fee
            FROM customers c
            LEFT JOIN cps_tiers t ON c.api_tier_id = t.id
            WHERE c.id = $1::int
            """,
            customer_id,
        )
        tier_name = tier_row["name"] if tier_row and tier_row["name"] else "none"
        tier_fee = Decimal(str(tier_row["monthly_fee"])) if tier_row and tier_row["monthly_fee"] is not None else Decimal("0")

        subtotal = tier_fee
        total += subtotal
        line_items.append({
            "product": "api",
            "label": "API Calling",
            "subtotal": _money(subtotal),
            "components": [
                {"label": f"CPS tier — {tier_name}", "amount": _money(tier_fee)},
            ],
        })

    # --- Voicemail (no billing line — decision D5 / owner decision O1) -------
    # Encrypted voicemail is LIVE (54_voicemail.sql: voicemail_boxes), but v1
    # has no voicemail pricing: rate_cdr() rates voicemail CDRs to zero and
    # this estimate deliberately carries NO voicemail line. Mailbox numbers
    # still count as the customer's numbers (/me counts.numbers,
    # services/customer_numbers.py). If the owner prices mailboxes later,
    # add the line here, counting LIVE boxes only (a deleted box is not
    # billable), e.g.:
    #
    #   vm_row = await conn.fetchrow(
    #       "SELECT COUNT(*)::int AS n FROM voicemail_boxes "
    #       "WHERE customer_id = $1::int AND status <> 'deleted'",
    #       customer_id,
    #   )
    #   boxes = vm_row["n"]
    #   if boxes:
    #       subtotal = VOICEMAIL_BOX_MRC * boxes
    #       total += subtotal
    #       line_items.append({
    #           "product": "voicemail",
    #           "label": "Visual Voicemail",
    #           "qty": boxes,
    #           "unit": "mailbox",
    #           "unit_price": _money(VOICEMAIL_BOX_MRC),
    #           "subtotal": _money(subtotal),
    #       })

    return {
        "currency": "USD",
        "disclaimer": _BILLING_DISCLAIMER,
        "account_type": account_type,
        "line_items": line_items,
        "total_monthly_estimate": _money(total),
    }


#: Traffic pattern (migration 63, TED contract C5): decides ONLY which carriers
#: deliver the customer's calls. 'premium' = Tier 1 carriers only
#: (carrier_trunks.tier1) first, then the other carriers if Tier 1 fails;
#: 'enterprise' = all carriers by zone priority. Stored in traffic_grade.
TRAFFIC_GRADES = ("enterprise", "premium")


#: Pre-63 values that TED builds already in production still send (their
#: edit dialog echoes the grade): stored as 'enterprise', never a 422.
LEGACY_TRAFFIC_GRADES = ("standard", "economy")


def _traffic_grade(v):
    """traffic_grade input: 'enterprise' or 'premium'; the legacy 'standard' /
    'economy' are stored as 'enterprise'; anything else is a 422 (never the
    CHECK's 500)."""
    if v is None or v in TRAFFIC_GRADES:
        return v
    if v in LEGACY_TRAFFIC_GRADES:
        return "enterprise"
    raise ValueError("traffic_grade must be 'enterprise' or 'premium'")


class AccountNumbers(BaseModel):
    """The five optional account numbers (migration 66), shared by create and
    update. Staff only; rules in services/customer_account_numbers.py."""
    macnum: Optional[str] = None
    parent_macnum: Optional[str] = None
    salesforce_account_id: Optional[str] = None
    connectwise_account_number: Optional[str] = None
    connectwise_company_id: Optional[str] = None

    @field_validator(*ACCOUNT_NUMBER_FIELDS, mode="before")
    @classmethod
    def validate_account_number(cls, v, info):
        """422 with a plain message. Raised as RequestValidationError, not
        ValueError: pydantic would add the refused value to the answer as
        ``input``, and some values (an unpaired surrogate, NaN) then fail to
        serialize, turning the 422 into a 500."""
        try:
            return normalize_account_number(info.field_name, v)
        except ValueError as exc:
            raise RequestValidationError([{
                "type": "value_error",
                "loc": ("body", info.field_name),
                "msg": str(exc),
            }]) from None


async def _write_customer(query: str, *values):
    """Run an INSERT / UPDATE on customers and return its row.

    When the database refuses a row (a bad ``status``, say), PostgreSQL's
    error carries the whole row, account numbers included, and uvicorn would
    log it with the traceback. Still a 500, but only the constraint's name is
    logged.
    """
    try:
        return await db.fetch_one(query, *values)
    except asyncpg.IntegrityConstraintViolationError as exc:
        logger.error("customers write refused by the database: sqlstate=%s constraint=%s",
                     exc.sqlstate, exc.constraint_name)
        raise HTTPException(status_code=500, detail="Internal Server Error") from None


class CustomerCreate(AccountNumbers):
    name: str
    account_type: str = "rcf"  # rcf, api, trunk, hybrid, ucaas
    credit_limit: float = 0
    traffic_grade: str = "enterprise"
    daily_limit: float = 500
    cpm_limit: int = 60
    ucaas_enabled: bool = False  # UCaaS add-on for api/trunk/hybrid customers

    @field_validator("account_type")
    @classmethod
    def reject_retired_api(cls, v: str) -> str:
        """422 for a NEW `api` account while API Calling is retired.

        `hybrid` stays allowed (it now means RCF + SIP Trunking). Existing api
        customers are untouched (CustomerUpdate cannot change account_type).
        """
        if v == "api" and not api_calling_enabled():
            raise ValueError(
                f"{API_CALLING_RETIRED_MESSAGE}: account_type 'api' can no longer "
                "be created (use rcf, trunk or hybrid)"
            )
        return v

    @field_validator("traffic_grade", mode="before")
    @classmethod
    def validate_traffic_grade(cls, v):
        return _traffic_grade(v)


class CustomerUpdate(AccountNumbers):
    name: Optional[str] = None
    status: Optional[str] = None
    credit_limit: Optional[float] = None
    traffic_grade: Optional[str] = None
    daily_limit: Optional[float] = None
    cpm_limit: Optional[int] = None
    ucaas_enabled: Optional[bool] = None

    @field_validator("traffic_grade", mode="before")
    @classmethod
    def validate_traffic_grade(cls, v):
        return _traffic_grade(v)


@router.get("")
async def list_customers(
    status: Optional[str] = None,
    account_type: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    customer_filter: int | None = Depends(get_support_read_filter),
    user: dict = Depends(get_current_user),
):
    """List customers with optional filters.

    Admins see every row with the full column set. Support sees every row but
    SLIM (financial/ops columns — balance, credit_limit, fraud_score,
    daily_limit, cpm_limit — are withheld). Both always get the five account
    numbers, null when empty (TED reads a missing key as "not supported").
    Tenant users see only their own row, also slim and additionally WITHOUT
    `traffic_grade` (internal routing grade) and the account numbers, rebuilt
    from the tenant allowlist
    (`tenant_redaction.TENANT_CUSTOMER_FIELDS`). Same response shape otherwise
    (id + name for dropdowns).
    """
    if user.get("role") == "admin":
        select_cols = f"""id, name, account_type, balance, credit_limit, status,
               traffic_grade, daily_limit, cpm_limit, fraud_score,
               ucaas_enabled, created_at, {ACCOUNT_NUMBER_COLUMNS_SQL}"""
    elif customer_filter is None:
        # Support (staff): slim, but keeps the internal routing grade.
        select_cols = f"""id, name, account_type, status,
               traffic_grade, ucaas_enabled, created_at, {ACCOUNT_NUMBER_COLUMNS_SQL}"""
    else:
        # Tenant: the allowlist columns only (tenant_redaction
        # .TENANT_CUSTOMER_FIELDS) — no traffic_grade (internal routing grade),
        # no account numbers.
        select_cols = """id, name, account_type, status,
               ucaas_enabled, created_at"""

    query = f"""
        SELECT {select_cols}
        FROM customers
        WHERE 1=1
    """
    values = []
    idx = 1

    if customer_filter is not None:
        query += f" AND id = ${idx}"
        values.append(customer_filter)
        idx += 1

    if status is not None:
        query += f" AND status = ${idx}"
        values.append(status)
        idx += 1

    if account_type is not None:
        query += f" AND account_type = ${idx}"
        values.append(account_type)
        idx += 1

    query += f" ORDER BY created_at DESC LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    results = await db.fetch_all(query, *values)
    if customer_filter is not None:
        return [tr.redact_customer_row(r) for r in results]
    return [dict(r) for r in results]


@router.post("")
async def create_customer(customer: CustomerCreate, admin: dict = Depends(require_admin)):
    """Create a new customer. Admin-only: provisioning."""
    # UCaaS account type always has UCaaS enabled implicitly
    ucaas_flag = True if customer.account_type == "ucaas" else customer.ucaas_enabled
    result = await _write_customer(
        f"""
        INSERT INTO customers (name, account_type, credit_limit, traffic_grade, daily_limit, cpm_limit, ucaas_enabled,
                               {ACCOUNT_NUMBER_COLUMNS_SQL})
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::text, $9::text, $10::text, $11::text, $12::text)
        RETURNING id, name, account_type, balance, status, traffic_grade, ucaas_enabled, created_at,
                  {ACCOUNT_NUMBER_COLUMNS_SQL}
        """,
        customer.name, customer.account_type, customer.credit_limit,
        customer.traffic_grade, customer.daily_limit, customer.cpm_limit, ucaas_flag,
        *(getattr(customer, field) for field in ACCOUNT_NUMBER_FIELDS),
    )
    return dict(result)


# NOTE: This literal `/me` route MUST be declared BEFORE the dynamic
# `/{customer_id}` route below. FastAPI matches routes in declaration order;
# if `/{customer_id}` came first, a request to `/me` would try to parse "me"
# as an int and fail with a 422 instead of reaching this handler.
@router.get("/me")
async def get_my_customer(user: dict = Depends(get_current_user)):
    """Return the authenticated caller's OWN customer record + product counts.

    Scope is derived ONLY from the JWT (never a client-supplied id). A caller
    with no associated customer (e.g. a pure platform admin) gets a 404 so we
    never leak the existence of other customers.

    `counts.numbers` = {total, by_product} over EVERY product the account
    owns (services/customer_numbers.py — number_routing; enabled or not;
    zero-count products omitted; api hidden). The legacy rcf / api_dids /
    trunks keys are unchanged.

    Tenants (user/readonly) get the allowlisted shape
    (`tenant_redaction.redact_my_customer`): no traffic_grade, daily_limit or
    cpm_limit (operations settings — not even SELECTed for them) and
    `counts.api_dids` always 0; `ucaas_enabled` (their own add-on flag, read
    by the UI) stays. Staff (admin/support, incl. an admin in "View as
    Customer") keep the full shape.
    """
    customer_id = user.get("customer_id")
    if customer_id is None:
        raise HTTPException(status_code=404, detail="No customer associated with this account")

    staff = tr.is_staff(user)
    ops_cols = "traffic_grade, daily_limit, cpm_limit," if staff else ""
    row = await db.fetch_one(
        f"""
        SELECT id, name, account_type, status, {ops_cols}
               ucaas_enabled, created_at
        FROM customers WHERE id = $1::int
        """,
        customer_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="No customer associated with this account")

    rcf_count = await db.fetch_one(
        "SELECT COUNT(*)::int AS n FROM rcf_numbers WHERE customer_id = $1::int",
        customer_id,
    )
    # API Calling is retired: while off the api_dids count is reported as 0
    # (key kept so the response shape is stable for the UI) and not queried.
    # A tenant never gets a real value (api is hidden from every customer
    # list), so it is only ever queried for staff with the flag on.
    if staff and api_calling_enabled():
        api_count = await db.fetch_one(
            "SELECT COUNT(*)::int AS n FROM api_dids WHERE customer_id = $1::int",
            customer_id,
        )
    else:
        api_count = {"n": 0}
    trunk_count = await db.fetch_one(
        "SELECT COUNT(*)::int AS n FROM sip_trunks WHERE customer_id = $1::int",
        customer_id,
    )
    # Product-agnostic numbers (rcf, trunk, voicemail, future arms; api is
    # hidden in the SQL regardless of API_CALLING_ENABLED).
    number_rows = await db.fetch_all(cn.count_by_product_sql("$1::int"), customer_id)

    c = dict(row)
    body = {
        "id": c["id"],
        "name": c["name"],
        "account_type": c["account_type"],
        "status": c["status"],
        "traffic_grade": c.get("traffic_grade"),
        "daily_limit": c.get("daily_limit"),
        "cpm_limit": c.get("cpm_limit"),
        "ucaas_enabled": c["ucaas_enabled"],
        "created_at": c["created_at"].isoformat() if c["created_at"] is not None else None,
        "counts": {
            "rcf": rcf_count["n"],
            "api_dids": api_count["n"],
            "trunks": trunk_count["n"],
            "numbers": cn.numbers_count(number_rows),
        },
    }
    # traffic_grade / daily_limit / cpm_limit are operations settings: staff
    # only (an admin in "View as Customer" mode is still role=admin and keeps
    # them). Tenants get the allowlist shape.
    return body if staff else tr.redact_my_customer(body)


# NOTE: like `/me` above, this literal `/me/billing` route MUST be declared
# BEFORE the dynamic `/{customer_id}/billing` route below, or FastAPI would try
# to parse "me" as an int and 422 before reaching this handler.
@router.get("/me/billing")
async def get_my_billing(user: dict = Depends(get_current_user)):
    """Estimated monthly recurring charges for the caller's OWN customer.

    READ-ONLY projection (MRC only). Scope comes exclusively from the JWT; a
    caller with no associated customer gets a 404 (no leak of other customers).
    Official invoicing is handled externally (Equinox) — this is an estimate.
    """
    customer_id = user.get("customer_id")
    if customer_id is None:
        raise HTTPException(status_code=404, detail="No customer associated with this account")

    pool = await db.get_pool()
    async with pool.acquire() as conn:
        return await compute_billing_estimate(conn, customer_id)


@router.get("/{customer_id}")
async def get_customer(customer_id: int, admin: dict = Depends(require_admin)):
    """Get customer by ID (admin only — full row incl. financials; customers
    read their own record via /me)."""
    result = await db.fetch_one(
        f"""
        SELECT id, name, account_type, balance, credit_limit, status,
               traffic_grade, daily_limit, cpm_limit, fraud_score,
               ucaas_enabled, created_at, {ACCOUNT_NUMBER_COLUMNS_SQL}
        FROM customers WHERE id = $1
        """,
        customer_id
    )
    if not result:
        raise HTTPException(status_code=404, detail="Customer not found")
    return dict(result)


@router.get("/{customer_id}/billing")
async def get_customer_billing(customer_id: int, admin: dict = Depends(require_admin)):
    """Admin: estimated monthly recurring charges for any customer.

    READ-ONLY projection (MRC only); official invoicing is external (Equinox).
    404 if the customer does not exist.
    """
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        return await compute_billing_estimate(conn, customer_id)


@router.put("/{customer_id}")
async def update_customer(
    customer_id: int, customer: CustomerUpdate, admin: dict = Depends(require_admin)
):
    """Update customer settings. Admin-only: billing/limits-affecting.

    An account number that is sent is written, null included (null or ""
    clears it). Every other field ignores null.
    """
    updates = []
    values = []
    idx = 1

    changes = customer.model_dump(exclude_none=True)
    changes.update(customer.model_dump(include=set(ACCOUNT_NUMBER_FIELDS), exclude_unset=True))
    for field, value in changes.items():
        cast = "::text" if field in ACCOUNT_NUMBER_FIELDS else ""
        updates.append(f"{field} = ${idx}{cast}")
        values.append(value)
        idx += 1

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    values.append(customer_id)
    query = f"""
        UPDATE customers SET {', '.join(updates)}, updated_at = NOW()
        WHERE id = ${idx}
        RETURNING id, name, account_type, status, traffic_grade, ucaas_enabled,
                  {ACCOUNT_NUMBER_COLUMNS_SQL}
    """

    result = await _write_customer(query, *values)
    if not result:
        raise HTTPException(status_code=404, detail="Customer not found")
    return dict(result)


@router.delete("/{customer_id}")
async def delete_customer(customer_id: int, admin: dict = Depends(require_admin)):
    """Delete a customer and all associated records. Admin-only: deprovisioning.

    All DELETEs are wrapped in a single transaction so that a failure
    midway does not leave orphaned records or a half-deleted customer.
    """
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Encrypted voicemail (migration 54): voicemail_boxes and
            # voicemail_customer_keys reference customers ON DELETE RESTRICT,
            # and an erased customer's key row is kept as a tombstone. Refuse
            # with a clear 409 instead of a ForeignKeyViolation 500.
            if await voicemail_schema_present(conn):
                vm = await conn.fetchrow(
                    """
                    SELECT EXISTS (SELECT 1 FROM voicemail_boxes
                                    WHERE customer_id = $1::int AND status <> 'deleted')
                        OR EXISTS (SELECT 1 FROM voicemail_customer_keys
                                    WHERE customer_id = $1::int AND status = 'active') AS live,
                           EXISTS (SELECT 1 FROM voicemail_boxes WHERE customer_id = $1::int)
                        OR EXISTS (SELECT 1 FROM voicemail_customer_keys
                                    WHERE customer_id = $1::int) AS history
                    """,
                    customer_id,
                )
                if vm["live"]:
                    raise HTTPException(
                        status_code=409,
                        detail="This customer has voicemail. Erase their voicemail first "
                               f"(POST /v1/voicemail/customers/{customer_id}/crypto-erase).",
                    )
                if vm["history"]:
                    raise HTTPException(
                        status_code=409,
                        detail="This customer's voicemail was erased; its erasure record must "
                               "be kept, so the customer can't be deleted. Close it instead.",
                    )
            # Delete dependent records first (FK constraints)
            await conn.execute("DELETE FROM rcf_numbers WHERE customer_id = $1", customer_id)
            await conn.execute("DELETE FROM api_dids WHERE customer_id = $1", customer_id)
            # Trunk children
            await conn.execute(
                "DELETE FROM trunk_dids WHERE trunk_id IN (SELECT id FROM sip_trunks WHERE customer_id = $1)",
                customer_id,
            )
            await conn.execute(
                "DELETE FROM trunk_auth_ips WHERE trunk_id IN (SELECT id FROM sip_trunks WHERE customer_id = $1)",
                customer_id,
            )
            await conn.execute("DELETE FROM sip_trunks WHERE customer_id = $1", customer_id)
            await conn.execute("DELETE FROM api_credentials WHERE customer_id = $1", customer_id)
            # Delete customer
            result = await conn.execute("DELETE FROM customers WHERE id = $1", customer_id)
            if result == "DELETE 0":
                raise HTTPException(status_code=404, detail="Customer not found")
    return {"status": "deleted", "customer_id": customer_id}


@router.get("/{customer_id}/balance")
async def get_balance(customer_id: int, admin: dict = Depends(require_admin)):
    """Get customer balance and credit info (admin only — financial data)."""
    result = await db.fetch_one(
        """
        SELECT id, balance, credit_limit, (balance + credit_limit) as available
        FROM customers WHERE id = $1
        """,
        customer_id
    )
    if not result:
        raise HTTPException(status_code=404, detail="Customer not found")
    return dict(result)


@router.post("/{customer_id}/credit")
async def add_credit(customer_id: int, amount: float, admin: dict = Depends(require_admin)):
    """Add credit to customer balance. Admin-only: financial write."""
    result = await db.fetch_one(
        """
        UPDATE customers SET balance = balance + $1, updated_at = NOW()
        WHERE id = $2
        RETURNING id, balance
        """,
        amount, customer_id
    )
    if not result:
        raise HTTPException(status_code=404, detail="Customer not found")
    return dict(result)

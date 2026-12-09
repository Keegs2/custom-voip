"""CDR (Call Detail Record) query and ingestion endpoints.

Tenant scoping (P0 security hardening): the QUERY side (query_cdrs / cdr_summary /
get_cdr / rate_cdr) is multi-tenant. CDRs expose caller/callee, cost, and full SIP
detail, so a non-admin must only ever see their OWN customer's CDRs:
  - query_cdrs / cdr_summary FORCE customer_id to the caller's own customer for
    non-admins (a spoofed/omitted customer_id query param is ignored), and honor
    the optional customer_id filter only for admins.
  - get_cdr folds the tenant predicate into the lookup so a cross-tenant uuid 404s
    (indistinguishable from missing — existence is not leaked).
  - rate_cdr is admin-only (manual re-rating is an operator action).

Programmable Voice (docs/PV_FOUNDATION_CONTRACT.md K8): a ``product_type=api``
leg is rated automatically when its CDR is ingested (``pv.rating``), and the
customer of such a call sees its price (``services/tenant_redaction.py``).
``GET /cdrs/unrated`` lists the legs that could not be rated, for an admin.
The INGEST side (ingest_cdr / bulk) is unchanged: it stays auth-exempt (FreeSWITCH
has no JWT) and ALWAYS returns 200 to prevent mod_json_cdr retry storms.
"""
from fastapi import APIRouter, HTTPException, Query, Request, Depends
from typing import Optional
from datetime import datetime, timedelta, timezone
from db import database as db
from auth.dependencies import (
    get_comms_customer, get_current_user, get_customer_filter, require_admin,
)
from auth.ingest import ingest_secret_ok, ingest_auth_error
from services import tenant_redaction as tr
from services import call_history
from pv import rating as pv_rating
import logging
import re

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# CDR Ingestion from FreeSWITCH mod_json_cdr
# ---------------------------------------------------------------------------

def _safe_int(value, default=None):
    """Convert a string value to int, returning default on failure."""
    if value is None:
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _safe_float(value, default=None):
    """Convert a string value to float, returning default on failure."""
    if value is None:
        return default
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def _safe_bigint(value, default=None):
    """Convert a string value to a big int, returning default on failure."""
    if value is None:
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _compute_r_factor(mos: float | None) -> float | None:
    """Compute R-factor from MOS using piecewise linear approximation.

    - MOS >= 4.5 -> R = 93
    - MOS >= 4.0 -> R = 80 + (MOS - 4.0) * 26
    - MOS >= 3.0 -> R = 60 + (MOS - 3.0) * 20
    - MOS <  3.0 -> R = MOS * 20
    """
    if mos is None:
        return None
    if mos >= 4.5:
        return 93.0
    if mos >= 4.0:
        return 80.0 + (mos - 4.0) * 26.0
    if mos >= 3.0:
        return 60.0 + (mos - 3.0) * 20.0
    return mos * 20.0


def _epoch_to_timestamp(epoch_str):
    """Convert a Unix epoch string to a timezone-aware datetime.

    Returns None if the epoch is 0, empty, or unparseable (e.g. unanswered
    calls report answer_epoch as "0").
    """
    if not epoch_str:
        return None
    try:
        epoch = int(epoch_str)
        if epoch == 0:
            return None
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    except (ValueError, TypeError):
        return None


def _get_callflow_caller_profile(body: dict) -> dict:
    """Extract the first caller_profile from the callflow array.

    FreeSWITCH's JSON CDR places caller_profile data under
    callflow[0].caller_profile. Some fields (destination_number,
    caller_id_number) are reliably present there but may be absent or
    malformed in the top-level variables dict.

    Handles both list and single-dict callflow structures.

    A softphone call that a person was added to ("three-way calling") is
    moved into the ``softphone_conf`` dialplan context, which puts a new
    entry at the top of the callflow whose destination is the private room
    name (``call_<customer>_<hex>``). That entry is skipped, so the row
    keeps the caller and the destination the call had before it became a
    conference: exactly what it would have stored without the feature.
    """
    callflow = body.get("callflow", [])
    if isinstance(callflow, list) and callflow:
        for entry in callflow:
            profile = entry.get("caller_profile", {}) if isinstance(entry, dict) else {}
            if isinstance(profile, dict) and profile.get("context") != "softphone_conf":
                return profile
        return callflow[0].get("caller_profile", {})
    elif isinstance(callflow, dict):
        return callflow.get("caller_profile", {})
    return {}


def _extract_uuid_best_effort(body: dict) -> Optional[str]:
    """Best-effort uuid extraction from a raw CDR body for error reporting.

    Mirrors the resolution order used in _process_cdr_body
    (variables -> core-uuid -> callflow caller_profile) so bulk-ingest
    failure entries can identify WHICH CDR failed even when processing
    rejected it.  Returns None when nothing is extractable.  Never raises.
    """
    try:
        variables = body.get("variables", {}) or {}
        uuid = variables.get("uuid") or body.get("core-uuid")
        if not uuid:
            uuid = _get_callflow_caller_profile(body).get("uuid")
        return str(uuid) if uuid else None
    except Exception:
        return None


def _clean_caller_id_number(raw: str | None) -> str | None:
    """Extract a clean phone number from a possibly SIP-formatted caller ID.

    FreeSWITCH variables.caller_id_number may contain the full SIP
    display format: '"DISPLAY NAME" <+15087282017>' or just the number.
    The callflow.caller_profile.caller_id_number is usually clean, but
    we normalize in either case.

    Returns the bare number (e.g. '+15087282017') or None.
    """
    if not raw:
        return None
    # Already a clean number (starts with + or digit)
    raw = raw.strip()
    if re.match(r'^\+?\d+$', raw):
        return raw
    # Try extracting from SIP angle-bracket format: "Name" <+1234>
    m = re.search(r'<([^>]+)>', raw)
    if m:
        return m.group(1).strip()
    # Try extracting any E.164-ish number from the string
    m = re.search(r'(\+?\d{7,15})', raw)
    if m:
        return m.group(1)
    # Return as-is if nothing matched; let downstream handle it
    return raw


async def _process_cdr_body(body: dict) -> dict:
    """Extract fields from a parsed FreeSWITCH JSON CDR and insert into the database.

    Field resolution order for key fields:
      - destination_number: variables -> callflow[0].caller_profile
      - caller_id_number:   callflow[0].caller_profile -> variables (cleaned)
      - uuid:               variables -> core-uuid -> callflow caller_profile

    Returns a dict with 'status' ('ok', 'duplicate', or 'error') and details.
    Never raises -- errors are caught, logged, and returned.
    """
    try:
        variables = body.get("variables", {})
        caller_profile = _get_callflow_caller_profile(body)

        if not variables and not caller_profile:
            logger.warning("CDR ingest: missing both 'variables' and 'callflow' in payload")
            return {"status": "error", "detail": "missing variables"}

        # ---- Extract and validate required fields -------------------------
        call_uuid = variables.get("uuid")
        if not call_uuid:
            # uuid is sometimes at the top level of the CDR as well
            call_uuid = body.get("core-uuid") or caller_profile.get("uuid")
        if not call_uuid:
            logger.warning("CDR ingest: missing uuid in variables and callflow")
            return {"status": "error", "detail": "missing uuid"}

        direction = str(variables.get("direction", "inbound"))
        product_type = str(variables.get("product_type", "trunk"))

        # destination_number: prefer variables, fall back to callflow
        # caller_profile.  Resolution ORDER is unchanged; a wrong destination
        # means wrong rating/billing, so divergence between the two sources
        # and any fallback resolution are logged at WARNING (was DEBUG --
        # invisible in production).
        dest_from_vars = variables.get("destination_number")
        dest_from_callflow = caller_profile.get("destination_number")
        destination = dest_from_vars
        if destination:
            if dest_from_callflow and str(dest_from_callflow) != str(destination):
                logger.warning(
                    "CDR ingest: destination_number mismatch for uuid=%s: "
                    "variables=%r vs callflow caller_profile=%r -- using "
                    "variables value (verify rating/billing destination)",
                    call_uuid, dest_from_vars, dest_from_callflow,
                )
        else:
            destination = dest_from_callflow
            if destination:
                logger.warning(
                    "CDR ingest: destination_number missing from variables "
                    "for uuid=%s; resolved from callflow caller_profile "
                    "fallback=%r (verify rating/billing destination)",
                    call_uuid, destination,
                )
        if not destination:
            logger.warning("CDR ingest: missing destination_number for uuid=%s", call_uuid)
            return {"status": "error", "detail": "missing destination"}

        start_time = _epoch_to_timestamp(variables.get("start_epoch"))
        end_time = _epoch_to_timestamp(variables.get("end_epoch"))
        if not start_time or not end_time:
            logger.warning(
                "CDR ingest: invalid start/end epoch for uuid=%s "
                "(start_epoch=%s, end_epoch=%s)",
                call_uuid,
                variables.get("start_epoch"),
                variables.get("end_epoch"),
            )
            return {"status": "error", "detail": "invalid timestamps"}

        # customer_id is NOT NULL in the schema; default to 0 for unmatched
        customer_id = _safe_int(variables.get("customer_id"), default=0)

        # ---- Optional fields ----------------------------------------------
        trunk_id = _safe_int(variables.get("trunk_id"))

        # caller_id_number: prefer callflow (clean number), fall back to
        # variables (may contain SIP display name format), then clean it.
        # Resolution ORDER is unchanged; fallback/divergence is logged at
        # WARNING (same silent-fallback pattern as destination_number above).
        cid_from_callflow = caller_profile.get("caller_id_number")
        cid_from_vars = variables.get("caller_id_number")
        caller_id = cid_from_callflow
        if not caller_id:
            caller_id = cid_from_vars
            if caller_id:
                logger.warning(
                    "CDR ingest: caller_id_number missing from callflow "
                    "caller_profile for uuid=%s; resolved from variables "
                    "fallback=%r", call_uuid, cid_from_vars,
                )
        elif cid_from_vars:
            # Compare CLEANED values: variables routinely carries the SIP
            # display format (e.g. '"NAME" <+1555...>') for the same number,
            # which is not a real divergence.
            cleaned_callflow_cid = _clean_caller_id_number(cid_from_callflow)
            cleaned_vars_cid = _clean_caller_id_number(cid_from_vars)
            if (cleaned_callflow_cid and cleaned_vars_cid
                    and cleaned_callflow_cid != cleaned_vars_cid):
                logger.warning(
                    "CDR ingest: caller_id_number mismatch for uuid=%s: "
                    "callflow caller_profile=%r vs variables=%r -- using "
                    "callflow value",
                    call_uuid, cid_from_callflow, cid_from_vars,
                )
        caller_id = _clean_caller_id_number(caller_id)

        answer_time = _epoch_to_timestamp(variables.get("answer_epoch"))

        duration_sec = _safe_int(variables.get("duration"), default=0)
        duration_ms = int(duration_sec * 1000)

        billsec = _safe_int(variables.get("billsec"), default=0)
        billable_ms = int(billsec * 1000)

        hangup_cause = variables.get("hangup_cause")
        if hangup_cause is not None:
            hangup_cause = str(hangup_cause)
        sip_code = _safe_int(variables.get("sip_term_status"))
        carrier_used = variables.get("carrier_used")
        if carrier_used is not None:
            carrier_used = str(carrier_used)
        traffic_grade = variables.get("traffic_grade")
        if traffic_grade is not None:
            traffic_grade = str(traffic_grade)
        freeswitch_node = variables.get("FreeSWITCH-Hostname")
        if freeswitch_node is not None:
            freeswitch_node = str(freeswitch_node)

        # Extract a destination prefix (up to first 6 digits after +) for
        # rate-lookup caching.  e.g. "+17743260301" -> "+17743"
        destination_prefix = str(destination[:6]) if destination else None

        # ---- RTP quality metrics ------------------------------------------
        mos = _safe_float(variables.get("rtp_audio_in_mos"))
        quality_pct = _safe_float(variables.get("rtp_audio_in_quality_percentage"))
        jitter_min_ms = _safe_float(variables.get("rtp_audio_in_jitter_min_variance"))
        jitter_max_ms = _safe_float(variables.get("rtp_audio_in_jitter_max_variance"))
        rtp_mean_interval = _safe_float(variables.get("rtp_audio_in_mean_interval"))
        # Compute average jitter from min/max variance (actual network jitter).
        # rtp_audio_in_mean_interval is the packet interval (always ~ptime),
        # NOT jitter — it was incorrectly used as jitter proxy before.
        if jitter_min_ms is not None and jitter_max_ms is not None:
            jitter_avg_ms = round((jitter_min_ms + jitter_max_ms) / 2, 3)
        elif jitter_max_ms is not None:
            jitter_avg_ms = jitter_max_ms
        else:
            jitter_avg_ms = jitter_min_ms  # None if both are None
        packet_loss_count = _safe_int(variables.get("rtp_audio_in_skip_packet_count"))
        packet_total_count = _safe_int(variables.get("rtp_audio_in_media_packet_count"))

        # Compute packet loss percentage
        packet_loss_pct = None
        if packet_loss_count is not None and packet_total_count and packet_total_count > 0:
            packet_loss_pct = round((packet_loss_count / packet_total_count) * 100, 2)

        flaw_total = _safe_int(variables.get("rtp_audio_in_flaw_total"))
        r_factor = _compute_r_factor(mos)

        rtp_audio_in_raw_bytes = _safe_bigint(variables.get("rtp_audio_in_raw_bytes"))
        rtp_audio_in_media_bytes = _safe_bigint(variables.get("rtp_audio_in_media_bytes"))
        rtp_audio_out_raw_bytes = _safe_bigint(variables.get("rtp_audio_out_raw_bytes"))
        rtp_audio_out_media_bytes = _safe_bigint(variables.get("rtp_audio_out_media_bytes"))
        rtp_audio_in_packet_count = _safe_int(variables.get("rtp_audio_in_packet_count"))
        rtp_audio_out_packet_count = _safe_int(variables.get("rtp_audio_out_packet_count"))
        rtp_jitter_burst_rate = _safe_float(variables.get("rtp_audio_in_jitter_burst_rate"))
        rtp_jitter_loss_rate = _safe_float(variables.get("rtp_audio_in_jitter_loss_rate"))
        read_codec = variables.get("read_codec")
        if read_codec is not None:
            read_codec = str(read_codec)
        write_codec = variables.get("write_codec")
        if write_codec is not None:
            write_codec = str(write_codec)

        # ---- Additional SIP detail fields ---------------------------------
        read_rate = _safe_int(variables.get("read_rate"))
        write_rate = _safe_int(variables.get("write_rate"))
        sip_from_user = variables.get("sip_from_user")
        if sip_from_user is not None:
            sip_from_user = str(sip_from_user)[:64]
        sip_to_user = variables.get("sip_to_user")
        if sip_to_user is not None:
            sip_to_user = str(sip_to_user)[:64]
        hangup_cause_q850 = _safe_int(variables.get("hangup_cause_q850"))
        sip_hangup_disposition = variables.get("sip_hangup_disposition")
        if sip_hangup_disposition is not None:
            sip_hangup_disposition = str(sip_hangup_disposition)[:30]
        sip_user_agent = variables.get("sip_user_agent")
        if sip_user_agent is not None:
            sip_user_agent = str(sip_user_agent)[:128]
        # network_addr: prefer callflow caller_profile, fall back to variables
        network_addr = caller_profile.get("network_addr") or variables.get("network_addr")
        if network_addr is not None:
            network_addr = str(network_addr)[:45]
        bridge_uuid = variables.get("bridge_uuid") or variables.get("call_uuid")
        if bridge_uuid is not None:
            bridge_uuid = str(bridge_uuid)[:64]

        # ---- SBC tracking -------------------------------------------------
        sbc_id = variables.get("sip_h_X-SBC-ID")
        if sbc_id is not None:
            sbc_id = str(sbc_id)[:30]

        # ---- Logging: summarize what we extracted -------------------------
        extracted = []
        dropped = []
        field_checks = {
            "mos": mos, "quality_pct": quality_pct,
            "jitter_min_ms": jitter_min_ms, "jitter_max_ms": jitter_max_ms,
            "jitter_avg_ms": jitter_avg_ms, "rtp_mean_interval": rtp_mean_interval,
            "packet_loss_count": packet_loss_count, "packet_total_count": packet_total_count,
            "packet_loss_pct": packet_loss_pct, "flaw_total": flaw_total,
            "r_factor": r_factor,
            "rtp_in_raw_bytes": rtp_audio_in_raw_bytes,
            "rtp_in_media_bytes": rtp_audio_in_media_bytes,
            "rtp_out_raw_bytes": rtp_audio_out_raw_bytes,
            "rtp_out_media_bytes": rtp_audio_out_media_bytes,
            "rtp_in_pkt_count": rtp_audio_in_packet_count,
            "rtp_out_pkt_count": rtp_audio_out_packet_count,
            "burst_rate": rtp_jitter_burst_rate, "loss_rate": rtp_jitter_loss_rate,
            "read_codec": read_codec, "write_codec": write_codec,
            "read_rate": read_rate, "write_rate": write_rate,
            "sip_from_user": sip_from_user, "sip_to_user": sip_to_user,
            "hangup_cause_q850": hangup_cause_q850,
            "sip_hangup_disposition": sip_hangup_disposition,
            "sip_user_agent": sip_user_agent,
            "network_addr": network_addr, "bridge_uuid": bridge_uuid,
            "sbc_id": sbc_id,
            "trunk_id": trunk_id, "carrier_used": carrier_used,
            "answer_time": answer_time, "sip_code": sip_code,
        }
        for fname, fval in field_checks.items():
            if fval is not None:
                extracted.append(fname)
            else:
                dropped.append(fname)

        logger.info(
            "CDR ingest: uuid=%s extracted %d fields (%s), "
            "%d fields null (%s)",
            call_uuid,
            len(extracted), ",".join(extracted) if extracted else "none",
            len(dropped), ",".join(dropped) if dropped else "none",
        )

        # ---- Insert with duplicate guard ----------------------------------
        # The cdrs table uses a composite PK (id, start_time) for TimescaleDB
        # hypertable partitioning, so ON CONFLICT on uuid is not available.
        # Instead we use a NOT EXISTS subquery to skip duplicates.
        #
        # IMPORTANT: every parameter gets an explicit ::type cast so asyncpg
        # never needs to infer PostgreSQL types.  This prevents
        # AmbiguousParameterError when values are None.
        result = await db.execute(
            """
            INSERT INTO cdrs (
                uuid, customer_id, product_type, trunk_id, direction,
                caller_id, destination, destination_prefix,
                start_time, answer_time, end_time,
                duration_ms, billable_ms,
                hangup_cause, sip_code, carrier_used, traffic_grade,
                freeswitch_node,
                mos, quality_pct, jitter_min_ms, jitter_max_ms, jitter_avg_ms,
                packet_loss_count, packet_total_count, packet_loss_pct,
                flaw_total, r_factor,
                rtp_audio_in_raw_bytes, rtp_audio_in_media_bytes,
                rtp_audio_out_raw_bytes, rtp_audio_out_media_bytes,
                rtp_audio_in_packet_count, rtp_audio_out_packet_count,
                rtp_audio_in_jitter_burst_rate, rtp_audio_in_jitter_loss_rate,
                rtp_audio_in_mean_interval,
                read_codec, write_codec,
                read_rate, write_rate,
                sip_from_user, sip_to_user,
                hangup_cause_q850, sip_hangup_disposition,
                sip_user_agent, network_addr, bridge_uuid,
                sbc_id
            )
            SELECT
                $1::varchar,  $2::int,       $3::varchar,  $4::int,       $5::varchar,
                $6::varchar,  $7::varchar,   $8::varchar,
                $9::timestamptz, $10::timestamptz, $11::timestamptz,
                $12::int,     $13::int,
                $14::varchar, $15::int,      $16::varchar,  $17::varchar,
                $18::varchar,
                $19::numeric, $20::numeric,  $21::numeric,  $22::numeric, $23::numeric,
                $24::int,     $25::int,      $26::numeric,
                $27::int,     $28::numeric,
                $29::bigint,  $30::bigint,
                $31::bigint,  $32::bigint,
                $33::int,     $34::int,
                $35::numeric, $36::numeric,
                $37::numeric,
                $38::varchar, $39::varchar,
                $40::int,     $41::int,
                $42::varchar, $43::varchar,
                $44::smallint, $45::varchar,
                $46::varchar, $47::varchar, $48::varchar,
                $49::varchar
            WHERE NOT EXISTS (
                SELECT 1 FROM cdrs WHERE uuid = $1::varchar
            )
            """,
            str(call_uuid),         # $1  uuid
            int(customer_id),       # $2  customer_id
            str(product_type),      # $3  product_type
            trunk_id,               # $4  trunk_id (int | None)
            str(direction),         # $5  direction
            caller_id,              # $6  caller_id (str | None)
            str(destination),       # $7  destination
            destination_prefix,     # $8  destination_prefix (str | None)
            start_time,             # $9  start_time (datetime)
            answer_time,            # $10 answer_time (datetime | None)
            end_time,               # $11 end_time (datetime)
            int(duration_ms),       # $12 duration_ms
            int(billable_ms),       # $13 billable_ms
            hangup_cause,           # $14 hangup_cause (str | None)
            sip_code,               # $15 sip_code (int | None)
            carrier_used,           # $16 carrier_used (str | None)
            traffic_grade,          # $17 traffic_grade (str | None)
            freeswitch_node,        # $18 freeswitch_node (str | None)
            mos,                    # $19 mos (float | None)
            quality_pct,            # $20 quality_pct (float | None)
            jitter_min_ms,          # $21 jitter_min_ms (float | None)
            jitter_max_ms,          # $22 jitter_max_ms (float | None)
            jitter_avg_ms,          # $23 jitter_avg_ms (float | None)
            packet_loss_count,      # $24 packet_loss_count (int | None)
            packet_total_count,     # $25 packet_total_count (int | None)
            packet_loss_pct,        # $26 packet_loss_pct (float | None)
            flaw_total,             # $27 flaw_total (int | None)
            r_factor,               # $28 r_factor (float | None)
            rtp_audio_in_raw_bytes,     # $29 (int | None)
            rtp_audio_in_media_bytes,   # $30 (int | None)
            rtp_audio_out_raw_bytes,    # $31 (int | None)
            rtp_audio_out_media_bytes,  # $32 (int | None)
            rtp_audio_in_packet_count,  # $33 (int | None)
            rtp_audio_out_packet_count, # $34 (int | None)
            rtp_jitter_burst_rate,      # $35 (float | None)
            rtp_jitter_loss_rate,       # $36 (float | None)
            rtp_mean_interval,          # $37 (float | None)
            read_codec,             # $38 read_codec (str | None)
            write_codec,            # $39 write_codec (str | None)
            read_rate,              # $40 read_rate (int | None)
            write_rate,             # $41 write_rate (int | None)
            sip_from_user,          # $42 sip_from_user (str | None)
            sip_to_user,            # $43 sip_to_user (str | None)
            hangup_cause_q850,      # $44 hangup_cause_q850 (int | None)
            sip_hangup_disposition,  # $45 sip_hangup_disposition (str | None)
            sip_user_agent,         # $46 sip_user_agent (str | None)
            network_addr,           # $47 network_addr (str | None)
            bridge_uuid,            # $48 bridge_uuid (str | None)
            sbc_id,                 # $49 sbc_id (str | None)
        )

        duplicate = bool(result and "INSERT 0 0" in result)

        # Programmable Voice legs are closed and rated here, exactly once. A
        # repeated CDR goes through the same step, so a leg whose first
        # attempt failed is rated when the CDR is posted again.
        if product_type == "api":
            await _finalize_pv_leg({
                "uuid": str(call_uuid), "customer_id": int(customer_id),
                "direction": direction, "caller_id": caller_id,
                "destination": str(destination), "start_time": start_time,
                "answer_time": answer_time, "end_time": end_time,
                "duration_seconds": duration_sec, "billsec": billsec,
                "hangup_cause": hangup_cause, "sip_code": sip_code,
                "node": freeswitch_node, "variables": variables,
            })

        if duplicate:
            logger.info("CDR ingest: duplicate skipped uuid=%s", call_uuid)
            return {"status": "duplicate", "uuid": call_uuid}

        logger.info(
            "CDR ingest: inserted uuid=%s customer=%s dest=%s duration=%ds "
            "hangup=%s sip_code=%s carrier=%s mos=%s",
            call_uuid, customer_id, destination, duration_sec,
            hangup_cause, sip_code, carrier_used, mos,
        )
        return {"status": "ok", "uuid": call_uuid}

    except Exception:
        logger.exception("CDR ingest: unexpected error processing CDR")
        return {"status": "error", "detail": "internal processing error"}


async def _finalize_pv_leg(cdr: dict) -> None:
    """Close and rate one Programmable Voice leg in one transaction. Never
    raises: the ingest always answers 200, and a leg left unrated is listed by
    ``GET /cdrs/unrated``."""
    try:
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await pv_rating.finalize_call_from_cdr(conn, cdr)
    except Exception:
        logger.exception("CDR ingest: could not finalise Programmable Voice leg uuid=%s",
                         cdr.get("uuid"))


@router.post("/ingest")
async def ingest_cdr(request: Request):
    """Receive a raw JSON CDR from FreeSWITCH mod_json_cdr and insert it.

    This endpoint is called directly by FreeSWITCH after each call ends.
    It must always return 200 -- returning an error causes FS to retry and
    can flood the endpoint with duplicate data.

    No authentication is required; FreeSWITCH calls this over the internal
    Docker network.

    Body size is implicitly constrained by the Pydantic-validated CDR shape
    (a single FreeSWITCH JSON CDR, typically 2-10 KB).

    SEC-2: requires the shared ``X-Ingest-Secret`` header (constant-time compared
    to env ``INGEST_SHARED_SECRET``); unset secret allows in dev with a loud warn.
    """
    if not ingest_secret_ok(request):
        return ingest_auth_error()
    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            body = await request.json()
        elif "x-www-form-urlencoded" in content_type:
            # mod_json_cdr with encode-values sends URL-encoded form with a 'cdr' field
            import json
            from urllib.parse import unquote
            form = await request.form()
            cdr_raw = form.get("cdr", "")
            if not cdr_raw:
                # Some versions send the JSON as the entire body without a field name
                raw_body = await request.body()
                cdr_raw = unquote(raw_body.decode("utf-8", errors="replace"))
            else:
                cdr_raw = str(cdr_raw)
            body = json.loads(cdr_raw)
        else:
            # Try raw body as JSON (mod_json_cdr may send without content-type)
            import json
            raw_body = await request.body()
            body = json.loads(raw_body.decode("utf-8", errors="replace"))
    except Exception as e:
        logger.warning("CDR ingest: failed to parse body: %s", e)
        return {"status": "error", "detail": "invalid JSON"}

    return await _process_cdr_body(body)


@router.post("/ingest/bulk")
async def ingest_cdr_bulk(request: Request):
    """Bulk-ingest CDR JSON files that were saved to disk by mod_json_cdr fallback.

    Accepts a JSON array of CDR objects (each one a full FreeSWITCH JSON CDR).
    Processes each CDR independently -- individual failures do not block others.
    Always returns 200 with a summary of results (same contract as the single
    /ingest endpoint: errors are reported in the body, never via status code).

    Response shape:
      - ok / duplicate / error / total: aggregate counts (unchanged).
      - failed: one entry per failed CDR -> {index, uuid, error}, so a caller
        can retry exactly the items that failed.  uuid is best-effort (null
        when not extractable from a malformed CDR).  Not truncated; each
        error string is capped at 500 chars, bounding the worst case
        (1000 items) to well under 1 MB.
      - errors: legacy alias of failed using the historical per-entry key
        "detail" instead of "error"; kept for backward compatibility.

    Usage from the VM to re-ingest fallback files:

        # One file at a time:
        curl -X POST http://127.0.0.1:8088/v1/cdrs/ingest \\
             -H 'Content-Type: application/json' \\
             -d @/var/log/freeswitch/json_cdr/a_]]<uuid>.cdr.json

        # Bulk (all files at once):
        jq -s '.' /var/log/freeswitch/json_cdr/a_*.cdr.json | \\
        curl -X POST http://127.0.0.1:8088/v1/cdrs/ingest/bulk \\
             -H 'Content-Type: application/json' -d @-

    SEC-2: requires the shared ``X-Ingest-Secret`` header (see /ingest).
    """
    if not ingest_secret_ok(request):
        return ingest_auth_error()
    try:
        body = await request.json()
    except Exception as e:
        logger.warning("CDR bulk ingest: failed to parse body: %s", e)
        return {"status": "error", "detail": "invalid JSON"}

    if not isinstance(body, list):
        return {"status": "error", "detail": "expected a JSON array of CDR objects"}

    # Guard against oversized bulk payloads — max 1000 CDRs per batch
    MAX_BULK_CDRS = 1000
    if len(body) > MAX_BULK_CDRS:
        return {
            "status": "error",
            "detail": f"batch too large: {len(body)} CDRs (max {MAX_BULK_CDRS})",
        }

    # Cap each error string rather than truncating the list: with max 1000
    # CDRs per batch the worst-case payload stays bounded, and the caller
    # gets a complete per-item failure list for targeted retry.
    MAX_ERROR_DETAIL_CHARS = 500

    results = {"ok": 0, "duplicate": 0, "error": 0, "total": len(body)}
    failed: list[dict] = []

    for i, cdr_body in enumerate(body):
        if not isinstance(cdr_body, dict):
            logger.warning("CDR bulk ingest: item %d is not a dict, skipping", i)
            results["error"] += 1
            failed.append({"index": i, "uuid": None, "error": "not a JSON object"})
            continue

        result = await _process_cdr_body(cdr_body)
        status = result.get("status", "error")
        if status in ("ok", "duplicate", "error"):
            results[status] += 1
        else:
            results["error"] += 1
            status = "error"

        if status == "error":
            failed.append({
                "index": i,
                "uuid": result.get("uuid") or _extract_uuid_best_effort(cdr_body),
                "error": str(result.get("detail") or "unknown error")[:MAX_ERROR_DETAIL_CHARS],
            })

    results["failed"] = failed
    # Legacy field: same entries with the historical "detail" key, kept for
    # backward compatibility (previously truncated to 50 -- no longer).
    results["errors"] = [
        {"index": f["index"], "uuid": f["uuid"], "detail": f["error"]}
        for f in failed
    ]

    logger.info(
        "CDR bulk ingest: processed %d CDRs (ok=%d, duplicate=%d, error=%d)",
        results["total"], results["ok"], results["duplicate"], results["error"],
    )
    return results


#: Columns of the CDR list (admin shape). Tenants get this list minus
#: services.tenant_redaction.FORBIDDEN_TENANT_CDR_KEYS (contract C6).
_CDR_LIST_COLUMNS = (
    "uuid", "customer_id", "product_type", "trunk_id", "direction",
    "caller_id", "destination", "start_time", "answer_time", "end_time",
    "duration_ms", "billable_ms", "rate_per_min", "total_cost",
    "hangup_cause", "sip_code", "carrier_used", "traffic_grade", "rated_at",
    "mos", "quality_pct", "jitter_min_ms", "jitter_max_ms", "jitter_avg_ms",
    "packet_loss_count", "packet_total_count", "packet_loss_pct",
    "flaw_total", "r_factor", "read_codec", "write_codec",
    "read_rate", "write_rate",
    "rtp_audio_in_raw_bytes", "rtp_audio_in_media_bytes",
    "rtp_audio_out_raw_bytes", "rtp_audio_out_media_bytes",
    "rtp_audio_in_packet_count", "rtp_audio_out_packet_count",
    "rtp_audio_in_jitter_burst_rate", "rtp_audio_in_jitter_loss_rate",
    "rtp_audio_in_mean_interval",
    "sip_from_user", "sip_to_user", "hangup_cause_q850",
    "sip_hangup_disposition", "sip_user_agent",
    "network_addr", "bridge_uuid", "sbc_id",
)

#: Columns of the single-CDR detail (admin shape).
_CDR_DETAIL_COLUMNS = (
    "uuid", "customer_id", "product_type", "trunk_id", "direction",
    "caller_id", "destination", "destination_prefix",
    "start_time", "answer_time", "end_time",
    "duration_ms", "billable_ms", "rate_per_min", "total_cost",
    "carrier_cost", "margin",
    "hangup_cause", "sip_code", "carrier_used", "traffic_grade",
    "fraud_score", "fraud_flags", "rated_at", "freeswitch_node",
    "mos", "quality_pct", "jitter_min_ms", "jitter_max_ms", "jitter_avg_ms",
    "packet_loss_count", "packet_total_count", "packet_loss_pct",
    "flaw_total", "r_factor",
    "rtp_audio_in_raw_bytes", "rtp_audio_in_media_bytes",
    "rtp_audio_out_raw_bytes", "rtp_audio_out_media_bytes",
    "rtp_audio_in_packet_count", "rtp_audio_out_packet_count",
    "rtp_audio_in_jitter_burst_rate", "rtp_audio_in_jitter_loss_rate",
    "rtp_audio_in_mean_interval",
    "read_codec", "write_codec",
    "read_rate", "write_rate",
    "sip_from_user", "sip_to_user", "hangup_cause_q850",
    "sip_hangup_disposition", "sip_user_agent",
    "network_addr", "bridge_uuid", "sbc_id",
)


@router.get("")
async def query_cdrs(
    customer_id: Optional[int] = None,
    trunk_id: Optional[int] = None,
    product_type: Optional[str] = None,
    direction: Optional[str] = None,
    destination: Optional[str] = None,
    sbc_id: Optional[str] = None,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    rated_only: bool = False,
    limit: int = Query(default=100, le=1000),
    offset: int = 0,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Query CDRs with filters. Non-admins are hard-scoped to their own customer;
    admins may optionally filter by customer_id (default: all customers)."""
    # Tenant scoping: a non-admin can only ever see their own customer's CDRs.
    # Override (do not merely default) any customer_id query param so a spoofed
    # or omitted value cannot widen the scope.
    if customer_filter is not None:
        customer_id = customer_filter

    # Default to last 24 hours if no date range
    if not start_date:
        start_date = datetime.now(timezone.utc) - timedelta(hours=24)
    if not end_date:
        end_date = datetime.now(timezone.utc)

    # C6 tenant redaction, SQL layer: a tenant query does not even read the
    # rating / routing / infrastructure columns.
    is_tenant = customer_filter is not None
    columns = tr.tenant_cdr_select(_CDR_LIST_COLUMNS) if is_tenant else _CDR_LIST_COLUMNS
    query = f"""
        SELECT {", ".join(columns)}
        FROM cdrs
        WHERE start_time >= $1 AND start_time <= $2
    """
    values = [start_date, end_date]
    idx = 3

    if customer_id:
        query += f" AND customer_id = ${idx}"
        values.append(customer_id)
        idx += 1

    if trunk_id:
        query += f" AND trunk_id = ${idx}"
        values.append(trunk_id)
        idx += 1

    if product_type:
        query += f" AND product_type = ${idx}"
        values.append(product_type)
        idx += 1

    if direction:
        query += f" AND direction = ${idx}"
        values.append(direction)
        idx += 1

    if destination:
        query += f" AND destination LIKE ${idx}"
        values.append(f"{destination}%")
        idx += 1

    # sbc_id is platform infrastructure: an admin-only filter.
    if sbc_id and not is_tenant:
        query += f" AND sbc_id = ${idx}"
        values.append(sbc_id)
        idx += 1

    if rated_only and not is_tenant:
        query += " AND rated_at IS NOT NULL"

    query += f" ORDER BY start_time DESC LIMIT ${idx} OFFSET ${idx + 1}"
    values.extend([limit, offset])

    results = await db.fetch_all(query, *values)

    # Convert to dicts and format times
    cdrs = []
    for r in results:
        cdr = dict(r)
        cdr["duration_seconds"] = (cdr.pop("duration_ms") or 0) / 1000
        cdr["billable_seconds"] = (cdr.pop("billable_ms") or 0) / 1000
        # C6 response layer: strip anything forbidden that still got here.
        cdrs.append(tr.redact_cdr_row(cdr) if is_tenant else cdr)

    return {"cdrs": cdrs, "count": len(cdrs), "offset": offset, "limit": limit}


@router.get("/summary")
async def cdr_summary(
    customer_id: Optional[int] = None,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    group_by: str = "day",  # day, hour, destination
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get CDR summary statistics. Non-admins are hard-scoped to their own
    customer (a spoofed/omitted customer_id is ignored); admins may filter."""
    # Tenant scoping: force the caller's own customer for non-admins so aggregate
    # spend/volume never spans tenants.
    if customer_filter is not None:
        customer_id = customer_filter

    if not start_date:
        start_date = datetime.now(timezone.utc) - timedelta(days=7)
    if not end_date:
        end_date = datetime.now(timezone.utc)

    # Build dynamic WHERE clause — start_date=$1, end_date=$2, customer_id=$3 (if present)
    cust_filter = ""
    if customer_id is not None:
        cust_filter = "AND customer_id = $3"

    if group_by == "day":
        query = f"""
            SELECT
                DATE(start_time) as date,
                product_type,
                direction,
                COUNT(*) as total_calls,
                COUNT(*) FILTER (WHERE answer_time IS NOT NULL) as answered_calls,
                SUM(duration_ms) / 1000 as total_duration_sec,
                SUM(total_cost) as total_cost
            FROM cdrs
            WHERE start_time >= $1 AND start_time <= $2 {cust_filter}
            GROUP BY DATE(start_time), product_type, direction
            ORDER BY date DESC
        """
    elif group_by == "destination":
        query = f"""
            SELECT
                SUBSTRING(destination, 1, 4) as prefix,
                COUNT(*) as total_calls,
                COUNT(*) FILTER (WHERE answer_time IS NOT NULL) as answered_calls,
                SUM(duration_ms) / 1000 as total_duration_sec,
                SUM(total_cost) as total_cost,
                AVG(duration_ms) FILTER (WHERE answer_time IS NOT NULL) / 1000 as avg_duration_sec
            FROM cdrs
            WHERE start_time >= $1 AND start_time <= $2 {cust_filter}
            GROUP BY prefix
            ORDER BY total_calls DESC
            LIMIT 50
        """
    else:  # hour
        query = f"""
            SELECT
                DATE_TRUNC('hour', start_time) as hour,
                COUNT(*) as total_calls,
                COUNT(*) FILTER (WHERE answer_time IS NOT NULL) as answered_calls,
                SUM(total_cost) as total_cost
            FROM cdrs
            WHERE start_time >= $1 AND start_time <= $2 {cust_filter}
            GROUP BY hour
            ORDER BY hour DESC
            LIMIT 168
        """

    values = [start_date, end_date]
    if customer_id is not None:
        values.append(customer_id)
    results = await db.fetch_all(query, *values)
    if customer_filter is not None:
        # C6: tenants never receive cost aggregates.
        return {"summary": [tr.redact_summary_row(r) for r in results], "group_by": group_by}
    return {"summary": [dict(r) for r in results], "group_by": group_by}


@router.get("/unrated")
async def unrated_pv_cdrs(
    days: int = Query(default=7, ge=1, le=90),
    limit: int = Query(default=200, ge=1, le=1000),
    admin: dict = Depends(require_admin),
):
    """Programmable Voice legs that are not rated (admin only): an answered
    leg whose destination has no rate, or one whose rating step failed. Add
    the rate, then ``POST /cdrs/{uuid}/rate``. Bounded to the last ``days``."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = await db.fetch_all(
        """
        SELECT uuid, customer_id, direction, caller_id, destination,
               start_time, end_time, billable_ms, hangup_cause
        FROM cdrs
        WHERE start_time >= $1::timestamptz
          AND rated_at IS NULL AND product_type = 'api'
        ORDER BY start_time DESC
        LIMIT $2::int
        """,
        since, limit,
    )
    unrated = []
    for r in rows:
        cdr = dict(r)
        cdr["answered_seconds"] = (cdr.pop("billable_ms") or 0) / 1000
        unrated.append(cdr)
    return {"unrated": unrated, "count": len(unrated), "days": days}


@router.get("/my-history")
async def my_call_history(
    limit: int = Query(default=50, ge=1, le=200),
    days: int = Query(default=30, ge=1, le=90),
    user: dict = Depends(get_current_user),
    comms_customer: int | None = Depends(get_comms_customer),
):
    """The signed-in user's own calls, from THEIR side (the softphone's
    history tab).

    ``direction`` here is per user — ``outbound`` = a call I placed,
    ``inbound`` = a call I received, ``missed`` = an inbound call my phone did
    not answer — and is derived at read time from which party the user's
    extension (or its assigned number) is. The stored ``cdrs.direction`` (the
    platform's direction, used by billing, reporting and the exports) is not
    read and never changed. One extension-to-extension call is one CDR; the
    caller and the callee each get it once, with the OTHER party as the remote.

    A user without a softphone extension has no history (empty list). Only
    party, time and talk time are returned: no rating or routing column.
    """
    user_id = int(user["sub"])
    # The same extension the softphone signs in as (routers/webrtc.py).
    ext = await db.fetch_one(
        """SELECT e.extension, e.assigned_did, e.customer_id
           FROM extensions e
           WHERE e.user_id = $1::int AND e.status = 'active'
             AND ($2::int IS NULL OR e.customer_id = $2::int)
           ORDER BY e.id
           LIMIT 1""",
        user_id, comms_customer,
    )
    if not ext:
        return {"items": [], "count": 0, "extension": None, "days": days}

    mine = call_history.own_keys(ext["extension"], ext["assigned_did"])
    variants = sorted(
        set(call_history.number_variants(ext["extension"]))
        | set(call_history.number_variants(ext["assigned_did"]))
    )
    since = datetime.now(timezone.utc) - timedelta(days=days)

    rows = await db.fetch_all(
        """SELECT uuid, caller_id, destination, start_time, billable_ms,
                  hangup_cause, bridge_uuid
           FROM cdrs
           WHERE customer_id = $1::int AND start_time >= $2
             AND (caller_id = ANY($3::text[]) OR destination = ANY($3::text[]))
           ORDER BY start_time DESC
           LIMIT $4""",
        ext["customer_id"], since, variants, limit,
    )

    # Names of the customer's other extensions, by extension and by number.
    names: dict[str, str] = {}
    for d in await db.fetch_all(
        """SELECT extension, assigned_did, display_name
           FROM extensions WHERE customer_id = $1::int AND status = 'active'""",
        ext["customer_id"],
    ):
        if not d["display_name"]:
            continue
        for key in call_history.own_keys(d["extension"], d["assigned_did"]):
            names.setdefault(key, d["display_name"])

    items = []
    for r in rows:
        entry = call_history.derive_entry(dict(r), mine, names)
        if entry is not None:
            items.append(entry)
    return {"items": items, "count": len(items), "extension": ext["extension"], "days": days}


@router.get("/{cdr_uuid}")
async def get_cdr(
    cdr_uuid: str,
    customer_filter: int | None = Depends(get_customer_filter),
):
    """Get a single CDR by UUID including all RTP quality metrics.

    Tenant-scoped: the tenant predicate is folded into the lookup so a non-admin
    requesting another tenant's (or a nonexistent) CDR gets an identical 404 —
    CDR existence is never leaked cross-tenant. Admins (NULL filter) see any CDR.
    """
    is_tenant = customer_filter is not None
    columns = tr.tenant_cdr_select(_CDR_DETAIL_COLUMNS) if is_tenant else _CDR_DETAIL_COLUMNS
    result = await db.fetch_one(
        f"""
        SELECT {", ".join(columns)}
        FROM cdrs WHERE uuid = $1 AND ($2::int IS NULL OR customer_id = $2)
        """,
        cdr_uuid, customer_filter
    )
    if not result:
        raise HTTPException(status_code=404, detail="CDR not found")

    cdr = dict(result)
    cdr["duration_seconds"] = (cdr.pop("duration_ms") or 0) / 1000
    cdr["billable_seconds"] = (cdr.pop("billable_ms") or 0) / 1000
    # Convert Decimal types to float for JSON serialization
    for key in ("mos", "quality_pct", "jitter_min_ms", "jitter_max_ms",
                "jitter_avg_ms", "packet_loss_pct", "r_factor",
                "rtp_audio_in_jitter_burst_rate", "rtp_audio_in_jitter_loss_rate",
                "rtp_audio_in_mean_interval", "rate_per_min", "total_cost",
                "carrier_cost", "margin", "price", "price_per_minute"):
        if cdr.get(key) is not None:
            cdr[key] = float(cdr[key])
    return tr.redact_cdr_row(cdr) if is_tenant else cdr


@router.post("/{cdr_uuid}/rate")
async def rate_cdr(cdr_uuid: str, admin: dict = Depends(require_admin)):
    """Manually trigger rating for a CDR. Admin-only: re-rating is an operator
    action that recomputes billable cost."""
    # Call the PostgreSQL rating function
    result = await db.fetch_one("SELECT rate_cdr($1) as cost", cdr_uuid)

    if result["cost"] is None:
        raise HTTPException(status_code=404, detail="CDR not found or already rated")

    return {"cdr_uuid": cdr_uuid, "cost": float(result["cost"]), "status": "rated"}

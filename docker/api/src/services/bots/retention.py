"""Transcript retention (owner decision 6; B6 ``BOTS_TRANSCRIPT_RETENTION_DAYS``).

Transcripts older than the setting (default 90 days) are deleted. The
conversation itself, its collections and usage stay; its ``has_transcript``
becomes false and ``transcript`` reads as null. Idempotent: any number of API
workers may run it.
"""
from __future__ import annotations

import logging
from typing import Optional

from db import database as db
from services.bots import settings

logger = logging.getLogger(__name__)


async def purge_transcripts(days: Optional[int] = None) -> int:
    """Delete transcripts older than ``days`` (the setting by default).
    Returns how many were deleted."""
    days = days if days is not None else settings.transcript_retention_days()
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM bot_transcripts WHERE created_at < NOW() - make_interval(days => $1::int)",
            int(days))
    deleted = int(result.split()[-1]) if result and result.startswith("DELETE") else 0
    if deleted:
        logger.info("Build-a-Bot retention: %d transcript(s) older than %d days deleted",
                    deleted, days)
    return deleted

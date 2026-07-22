from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job
from app.scrapers.base import RawJob
from app.scrapers.dedup import deduplicate
from app.services.verification_service import job_verifier


logger = logging.getLogger(__name__)


def _truncate(value: str | None, limit: int) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[:limit].rstrip()


async def upsert_job(db: AsyncSession, raw_job: RawJob, is_stale: bool) -> str:
    result = await db.execute(select(Job).where(Job.source_url == raw_job.source_url))
    existing = result.scalar_one_or_none()

    if existing:
        existing.last_seen = datetime.now(timezone.utc)
        existing.is_active = not is_stale
        if raw_job.posted_date and not existing.posted_date:
            existing.posted_date = raw_job.posted_date
        if raw_job.location and not existing.location:
            existing.location = _truncate(raw_job.location, 255)
        if raw_job.description and len(raw_job.description) > len(existing.description_text or ""):
            existing.description_text = raw_job.description
        if raw_job.tags:
            existing.tags = sorted(set((existing.tags or []) + raw_job.tags))
        await db.commit()
        return "updated"

    db.add(
        Job(
            id=uuid.uuid4(),
            title=_truncate(raw_job.title, 500) or "Untitled",
            company=_truncate(raw_job.company, 255) or "Unknown",
            location=_truncate(raw_job.location, 255),
            description_text=raw_job.description,
            source_url=_truncate(raw_job.source_url, 2048) or "",
            source_name=_truncate(raw_job.source_name, 100) or "Unknown",
            salary_min=raw_job.salary_min,
            salary_max=raw_job.salary_max,
            salary_currency=_truncate(raw_job.salary_currency, 10),
            posted_date=raw_job.posted_date,
            tags=raw_job.tags or [],
            is_active=not is_stale,
            first_seen=datetime.now(timezone.utc),
            last_seen=datetime.now(timezone.utc),
        )
    )
    await db.commit()
    return "new"


async def verify_and_store_jobs(db: AsyncSession, raw_jobs: list[RawJob]) -> dict[str, Any]:
    unique_jobs = deduplicate(raw_jobs)
    stats: dict[str, Any] = {
        "found": len(raw_jobs),
        "deduplicated": len(unique_jobs),
        "new": 0,
        "updated": 0,
        "failed": 0,
        "skipped": 0,
        "descriptions_flagged": 0,
        "descriptions_enriched": 0,
        "rejection_reasons": {},
    }
    for raw_job in unique_jobs:
        try:
            result = await job_verifier.verify(raw_job)
            if not result["passed"]:
                stats["skipped"] += 1
                reason = str(result.get("reason") or "unknown")
                stats["rejection_reasons"][reason] = stats["rejection_reasons"].get(reason, 0) + 1
                continue
            description_issues = result.get("description_issues") or []
            if description_issues:
                stats["descriptions_flagged"] += 1
                source_text = str(result.get("source_text") or "").strip()
                if (
                    len(source_text) >= 1000
                    and len(source_text) >= max(1200, int(len(raw_job.description) * 1.35))
                ):
                    raw_job = raw_job.model_copy(
                        update={
                            "description": source_text,
                            "tags": sorted(set([*raw_job.tags, "source_description_enriched"])),
                        }
                    )
                    stats["descriptions_enriched"] += 1
            outcome = await upsert_job(db, raw_job, is_stale=result.get("is_stale", False))
            stats[outcome] += 1
            await asyncio.sleep(0.1)
        except Exception as exc:
            await db.rollback()
            logger.warning("Failed to store TheirStack job %s: %s", raw_job.source_url, exc)
            stats["failed"] += 1
    return stats

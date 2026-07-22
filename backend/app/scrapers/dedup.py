from difflib import SequenceMatcher
from app.scrapers.base import RawJob


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


def canonical(value: str | None) -> str:
    return (value or "").lower().strip().rstrip("/")


def exact_keys(job: RawJob) -> set[str]:
    keys: set[str] = set()
    if job.provider_job_id:
        keys.add(f"{job.source_name}:id:{canonical(job.provider_job_id)}")
    for url in [job.final_url, job.provider_source_url, job.provider_url, job.source_url]:
        if url:
            keys.add(f"url:{canonical(url)}")
    return keys


def completeness(job: RawJob) -> int:
    return (
        len(job.description or "")
        + (300 if job.final_url else 0)
        + (200 if job.provider_job_id else 0)
        + (100 if job.posted_date else 0)
        + (80 if job.salary_min is not None or job.salary_max is not None else 0)
        + (20 * len(job.tags or []))
    )


def is_duplicate(job_a: RawJob, job_b: RawJob, threshold: float = 0.93) -> bool:
    if exact_keys(job_a) & exact_keys(job_b):
        return True
    title_sim = similarity(job_a.title, job_b.title)
    company_sim = similarity(job_a.company, job_b.company)
    location_a = canonical(job_a.location)
    location_b = canonical(job_b.location)
    same_location = not location_a or not location_b or location_a == location_b
    return title_sim >= threshold and company_sim >= 0.96 and same_location


def deduplicate(jobs: list[RawJob]) -> list[RawJob]:
    """Remove duplicate jobs, preferring exact IDs/URLs and the more complete record."""
    unique: list[RawJob] = []
    for job in jobs:
        duplicate_index = None
        for index, existing in enumerate(unique):
            if is_duplicate(job, existing):
                duplicate_index = index
                break
        if duplicate_index is None:
            unique.append(job)
        elif completeness(job) > completeness(unique[duplicate_index]):
            unique[duplicate_index] = job
    return unique

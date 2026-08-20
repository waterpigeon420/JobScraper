from __future__ import annotations

import csv
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import get_settings
from app.scrapers.dedup import completeness, is_duplicate
from app.scrapers.base import RawJob
from app.services.verification_service import description_quality_issues


THEIRSTACK_BASE_URL = "https://api.theirstack.com"
THEIRSTACK_JOBS_SEARCH = "/v1/jobs/search"
THEIRSTACK_DEFAULT_BLOCKED_TITLE_TERMS = [
    "sr",
    "sr.",
    "senior",
    "staff",
    "principal",
    "lead",
    "manager",
    "architect",
    "director",
]

DISCARD_SAMPLE_LIMIT = 3
DISCARD_STAGE_ORDER = [
    "missing_url",
    "company_mismatch",
    "closed_or_expired",
    "location",
    "seniority_title",
    "max_years_exceeded",
    "blocked_domain",
    "stale_posting",
    "missing_title_or_company",
    "duplicate",
    "other_filter",
]
DISCARD_STAGE_LABELS = {
    "missing_url": "killed by: missing URL",
    "company_mismatch": "killed by: company mismatch",
    "closed_or_expired": "killed by: closed/expired",
    "location": "killed by: location",
    "seniority_title": "killed by: seniority title",
    "max_years_exceeded": "killed by: max years exceeded",
    "blocked_domain": "killed by: blocked domain",
    "stale_posting": "killed by: stale posting",
    "missing_title_or_company": "killed by: missing title/company",
    "duplicate": "killed by: duplicate",
    "other_filter": "killed by: other filter",
}
FILTER_REASON_TO_DISCARD_STAGE = {
    "missing_required_url": "missing_url",
    "company_only_mismatch": "company_mismatch",
    "closed_or_expired": "closed_or_expired",
    "excluded_location": "location",
    "blocked_title": "seniority_title",
    "exceeds_experience_years": "max_years_exceeded",
    "blocked_domain": "blocked_domain",
    "older_than_configured_max_age": "stale_posting",
}


def normalize_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def flatten_terms(values: Any) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        return [values]
    if isinstance(values, list):
        return [str(item) for item in values]
    return []


@dataclass
class TheirStackQuery:
    payload: dict[str, Any]

    @property
    def limit(self) -> int:
        return int(self.payload.get("limit") or 0)


class TheirStackClient:
    def __init__(self, api_key: str | None = None) -> None:
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.theirstack_api_key
        if not self.api_key:
            raise ValueError("THEIRSTACK_API_KEY must be set in .env.")

    async def search_jobs(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", THEIRSTACK_JOBS_SEARCH, json=payload)

    async def _request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        async with httpx.AsyncClient(base_url=THEIRSTACK_BASE_URL, headers=headers, timeout=120) as client:
            try:
                response = await client.request(method, path, **kwargs)
            except httpx.TimeoutException as exc:
                raise RuntimeError(f"TheirStack request timed out for {path}: {type(exc).__name__}") from exc
            except httpx.RequestError as exc:
                raise RuntimeError(f"TheirStack request failed for {path}: {type(exc).__name__}: {exc!r}") from exc
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise RuntimeError(
                    f"TheirStack HTTP {response.status_code} for {path}: {response.text[:500]}"
                ) from exc
            try:
                return response.json()
            except ValueError as exc:
                raise RuntimeError(f"TheirStack returned non-JSON response for {path}: {response.text[:500]}") from exc


def build_theirstack_query(
    config: dict[str, Any],
    limit: int | None = None,
    excluded_job_ids: list[str] | None = None,
) -> TheirStackQuery:
    provider_config = config.get("theirstack", {})
    roles = flatten_terms(provider_config.get("roles")) or [
        *flatten_terms(config.get("roles", {}).get("primary")),
        *flatten_terms(config.get("roles", {}).get("secondary")),
    ]
    blocked_title_terms = (
        flatten_terms(provider_config.get("blocked_title_terms"))
        or flatten_terms(config.get("experience", {}).get("exclude"))
        or THEIRSTACK_DEFAULT_BLOCKED_TITLE_TERMS
    )
    location_patterns = flatten_terms(provider_config.get("location_patterns"))
    country_codes = flatten_terms(provider_config.get("country_codes")) or ["CA", "US"]
    technology_keywords = flatten_terms(provider_config.get("technology_keywords"))
    blocked_description_patterns = flatten_terms(provider_config.get("job_description_pattern_not"))
    blocked_domains = flatten_terms(provider_config.get("blocked_domains"))
    url_mode = str(provider_config.get("url_mode") or "union")
    configured_required_properties = flatten_terms(provider_config.get("property_exists_and"))
    property_exists_and = configured_required_properties
    if not property_exists_and and url_mode == "final_only":
        property_exists_and = ["final_url"]

    resolved_limit = int(limit or provider_config.get("run_credit_budget") or 30)
    payload: dict[str, Any] = {
        "limit": max(1, resolved_limit),
        "posted_at_max_age_days": int(provider_config.get("posted_at_max_age_days") or 7),
        "job_title_or": roles,
        "job_title_not": blocked_title_terms,
        "job_country_code_or": country_codes,
        "include_total_results": False,
        "order_by": [{"desc": True, "field": "date_posted"}],
    }
    if location_patterns:
        payload["job_location_pattern_or"] = location_patterns
    if technology_keywords:
        payload["job_description_contains_or"] = technology_keywords
    if blocked_description_patterns:
        payload["job_description_pattern_not"] = blocked_description_patterns
    if blocked_domains:
        payload["url_domain_not"] = blocked_domains
    if property_exists_and:
        payload["property_exists_and"] = property_exists_and
    if provider_config.get("remote") is not None:
        payload["remote"] = bool(provider_config.get("remote"))
    if excluded_job_ids:
        payload["job_id_not"] = excluded_job_ids

    return TheirStackQuery(payload=drop_empty_values(payload))


def drop_empty_values(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in payload.items()
        if value is not None and value != [] and value != ""
    }


def raw_jobs_from_theirstack_response(
    response: dict[str, Any],
    config: dict[str, Any] | None = None,
    apply_filters: bool = True,
) -> list[RawJob]:
    jobs = []
    provider_config = dict((config or {}).get("theirstack", {}))
    provider_config.setdefault("hard_max_years", (config or {}).get("experience", {}).get("hard_max_years", 4))
    provider_config.setdefault("excluded_location_terms", (config or {}).get("locations", {}).get("exclude", []))
    seen_urls = set()
    for item in extract_job_items(response):
        if apply_filters and should_skip_theirstack_item(item, provider_config):
            continue
        job = raw_job_from_theirstack_item(item, provider_config)
        if job is None:
            continue
        if apply_filters and should_skip_company(item, provider_config):
            continue
        if job.source_url in seen_urls:
            continue
        seen_urls.add(job.source_url)
        jobs.append(job)
    return jobs


def build_discard_report(
    responses: list[dict[str, Any]],
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    provider_config = dict((config or {}).get("theirstack", {}))
    provider_config.setdefault("hard_max_years", (config or {}).get("experience", {}).get("hard_max_years", 4))
    provider_config.setdefault("excluded_location_terms", (config or {}).get("locations", {}).get("exclude", []))

    counts = {stage: 0 for stage in DISCARD_STAGE_ORDER}
    samples = {stage: [] for stage in DISCARD_STAGE_ORDER}
    duplicate_candidates: list[RawJob] = []
    records_returned = 0

    for response in responses:
        for item in extract_job_items(response):
            records_returned += 1
            reason = theirstack_filter_reason(item, provider_config)
            if reason:
                stage = FILTER_REASON_TO_DISCARD_STAGE.get(reason, "other_filter")
                increment_discard_stage(counts, samples, stage, discard_title(item))
                continue

            job = raw_job_from_theirstack_item(item, provider_config)
            if job is None:
                increment_discard_stage(counts, samples, "missing_title_or_company", discard_title(item))
                continue
            duplicate_candidates.append(job)

    survivors: list[RawJob] = []
    for job in duplicate_candidates:
        duplicate_index = next(
            (index for index, existing in enumerate(survivors) if is_duplicate(job, existing)),
            None,
        )
        if duplicate_index is None:
            survivors.append(job)
            continue
        if completeness(job) > completeness(survivors[duplicate_index]):
            increment_discard_stage(counts, samples, "duplicate", survivors[duplicate_index].title)
            survivors[duplicate_index] = job
        else:
            increment_discard_stage(counts, samples, "duplicate", job.title)

    survived = len(survivors)
    accounted = sum(counts.values()) + survived
    return {
        "records_returned_by_api": records_returned,
        "counts": counts,
        "samples": {stage: titles for stage, titles in samples.items() if titles},
        "survived": survived,
        "accounted": accounted,
        "unaccounted": records_returned - accounted,
        "order": [*DISCARD_STAGE_ORDER, "survived"],
    }


def increment_discard_stage(
    counts: dict[str, int],
    samples: dict[str, list[str]],
    stage: str,
    title: str,
) -> None:
    counts[stage] = counts.get(stage, 0) + 1
    stage_samples = samples.setdefault(stage, [])
    if len(stage_samples) < DISCARD_SAMPLE_LIMIT:
        stage_samples.append(title or "Unknown title")


def discard_title(item: dict[str, Any]) -> str:
    return str(first_present(item, ["job_title", "title", "name"]) or "Unknown title").strip()


def raw_job_from_theirstack_item(
    item: dict[str, Any],
    provider_config: dict[str, Any],
) -> RawJob | None:
    title = str(first_present(item, ["job_title", "title", "name"]) or "").strip()
    company = clean_company_name(item)
    selected = select_job_url(item, str(provider_config.get("url_mode") or "union"))
    if not title or not company or not selected.url:
        return None
    return RawJob(
        title=title,
        company=company,
        location=clean_location(item),
        description=clean_description(item),
        source_url=selected.url,
        source_name="TheirStack",
        provider_job_id=job_identity(item) or None,
        final_url=clean_final_url(item) or None,
        provider_source_url=clean_provider_source_url(item) or None,
        provider_url=clean_provider_url(item) or None,
        selected_url_type=selected.kind,
        salary_min=parse_int(first_present(item, ["salary_min", "min_annual_salary_usd", "salary_min_usd"])),
        salary_max=parse_int(first_present(item, ["salary_max", "max_annual_salary_usd", "salary_max_usd"])),
        salary_currency=first_present(item, ["salary_currency", "currency"]),
        min_years_required=extract_min_year_requirement(f"{title}\n{clean_description(item)}"),
        posted_date=parse_theirstack_datetime(first_present(item, ["date_posted", "posted_at", "created_at"])),
        tags=build_tags(item),
        raw_html=None,
    )


def format_discard_report(report: dict[str, Any]) -> str:
    rows: list[tuple[str, int, list[str]]] = [
        ("records returned by API:", int(report.get("records_returned_by_api") or 0), []),
    ]
    counts = report.get("counts") if isinstance(report.get("counts"), dict) else {}
    samples = report.get("samples") if isinstance(report.get("samples"), dict) else {}
    for stage in DISCARD_STAGE_ORDER:
        sample_titles = samples.get(stage, []) if isinstance(samples.get(stage), list) else []
        rows.append((DISCARD_STAGE_LABELS.get(stage, f"killed by: {stage}"), int(counts.get(stage) or 0), sample_titles))
    rows.append(("survived:", int(report.get("survived") or 0), []))

    label_width = max(len(label) for label, _, _ in rows) + 2
    count_width = max(1, max(len(str(count)) for _, count, _ in rows))
    lines = ["Discard counters:"]
    for label, count, sample_titles in rows:
        sample = ""
        if count and sample_titles:
            sample = f"  sample: {'; '.join(str(title) for title in sample_titles[:DISCARD_SAMPLE_LIMIT])}"
        lines.append(f"{label:<{label_width}}{count:>{count_width}}{sample}")
    unaccounted = int(report.get("unaccounted") or 0)
    if unaccounted:
        lines.append(f"WARNING: {unaccounted} provider record(s) were not accounted for by discard instrumentation.")
    return "\n".join(lines)


def extract_job_items(response: dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(response.get("data"), list):
        return [item for item in response["data"] if isinstance(item, dict)]
    if isinstance(response.get("jobs"), list):
        return [item for item in response["jobs"] if isinstance(item, dict)]
    if isinstance(response.get("results"), list):
        return [item for item in response["results"] if isinstance(item, dict)]
    return []


def job_identity(item: dict[str, Any]) -> str:
    return str(first_present(item, ["id", "job_id", "their_job_id"]) or "").strip()


def collect_job_ids(response: dict[str, Any]) -> list[str]:
    ids = []
    seen = set()
    for item in extract_job_items(response):
        job_id = job_identity(item)
        if job_id and job_id not in seen:
            seen.add(job_id)
            ids.append(job_id)
    return ids


def should_skip_theirstack_item(item: dict[str, Any], provider_config: dict[str, Any]) -> bool:
    return theirstack_filter_reason(item, provider_config) is not None


def theirstack_filter_reason(item: dict[str, Any], provider_config: dict[str, Any]) -> str | None:
    title = str(first_present(item, ["job_title", "title", "name"]) or "")
    selected = select_job_url(item, str(provider_config.get("url_mode") or "union"))
    source_url = selected.url
    posted_date = parse_theirstack_datetime(first_present(item, ["date_posted", "posted_at", "created_at"]))
    senior_allowed = is_senior_title_allowlisted(title, provider_config)

    if not source_url:
        return "missing_required_url"

    if should_skip_company(item, provider_config):
        return "company_only_mismatch"

    if item.get("closed_at") or item.get("expired_at"):
        return "closed_or_expired"

    if is_excluded_location(item, provider_config):
        return "excluded_location"

    blocked_terms = flatten_terms(provider_config.get("blocked_title_terms")) or THEIRSTACK_DEFAULT_BLOCKED_TITLE_TERMS
    if not senior_allowed and any(
        re.search(rf"(?<![a-zA-Z0-9]){re.escape(term)}(?![a-zA-Z0-9])", title, flags=re.IGNORECASE)
        for term in blocked_terms
    ):
        return "blocked_title"

    hard_max_years = provider_config.get("hard_max_years")
    minimum_years = extract_min_year_requirement(f"{title}\n{clean_description(item)}")
    if hard_max_years is not None and minimum_years is not None:
        if minimum_years > int(hard_max_years):
            return "exceeds_experience_years"

    blocked_domains = flatten_terms(provider_config.get("blocked_domains"))
    host = urlparse(source_url).netloc.lower()
    if host and any(domain.lower() in host for domain in blocked_domains):
        return "blocked_domain"

    max_age_days = provider_config.get("posted_at_max_age_days")
    if max_age_days is not None and posted_date is not None:
        now = datetime.now(timezone.utc)
        posted = posted_date.astimezone(timezone.utc) if posted_date.tzinfo else posted_date.replace(tzinfo=timezone.utc)
        if now - posted > timedelta(days=int(max_age_days)):
            return "older_than_configured_max_age"

    return None


def is_excluded_location(item: dict[str, Any], provider_config: dict[str, Any]) -> bool:
    country_code = str(first_present(item, ["country_code", "job_country_code"]) or "").upper()
    excluded_country_codes = {term.upper() for term in flatten_terms(provider_config.get("excluded_country_codes"))}
    if country_code and country_code in excluded_country_codes:
        return True

    locations = item.get("locations")
    if isinstance(locations, list):
        for location in locations:
            if not isinstance(location, dict):
                continue
            nested_code = str(location.get("country_code") or "").upper()
            if nested_code and nested_code in excluded_country_codes:
                return True

    excluded_terms = [term.lower() for term in flatten_terms(provider_config.get("excluded_location_terms"))]
    if not excluded_terms:
        return False
    location_text = " ".join(
        str(value)
        for value in [
            item.get("location"),
            item.get("short_location"),
            item.get("long_location"),
            item.get("country"),
            item.get("state"),
            item.get("city"),
        ]
        if value
    ).lower()
    if isinstance(locations, list):
        location_text += " " + " ".join(
            str(value).lower()
            for location in locations
            if isinstance(location, dict)
            for value in [
                location.get("display_name"),
                location.get("country_name"),
                location.get("state"),
                location.get("city"),
            ]
            if value
        )
    return any(term and term.lower() in location_text for term in excluded_terms)


def is_senior_title_allowlisted(title: str, provider_config: dict[str, Any]) -> bool:
    normalized_title = normalize_text(title)
    for phrase in flatten_terms(provider_config.get("senior_title_allowlist")):
        normalized_phrase = normalize_text(phrase)
        if normalized_phrase and normalized_phrase in normalized_title:
            return True
    return False


def extract_year_requirements(text: str) -> list[int]:
    years: list[int] = []
    patterns = [
        r"(\d+)\+?\s*(?:years|yrs)\b",
        r"(\d+)\s*-\s*(\d+)\s*(?:years|yrs)\b",
        r"(\d+)\s*to\s*(\d+)\s*(?:years|yrs)\b",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            nums = [int(value) for value in match.groups() if value and value.isdigit()]
            if nums:
                years.append(max(nums))
    return years


def extract_min_year_requirements(text: str) -> list[int]:
    years: list[int] = []
    matched_spans: list[tuple[int, int]] = []
    patterns = [
        r"(\d+)\s*[-–]\s*(\d+)\s*(?:years|yrs)\b",
        r"(\d+)\s*to\s*(\d+)\s*(?:years|yrs)\b",
        r"(\d+)\s*(?:\+|or\s+more)?\s*(?:years|yrs)\b",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            span = match.span()
            if any(span[0] < existing[1] and existing[0] < span[1] for existing in matched_spans):
                continue
            nums = [int(value) for value in match.groups() if value and value.isdigit()]
            if nums:
                years.append(min(nums))
                matched_spans.append(span)
    word_values = {
        "zero": 0,
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
        "eleven": 11,
        "twelve": 12,
        "thirteen": 13,
        "fourteen": 14,
        "fifteen": 15,
        "sixteen": 16,
        "seventeen": 17,
        "eighteen": 18,
        "nineteen": 19,
        "twenty": 20,
    }
    word_pattern = rf"\b({'|'.join(word_values)})\s*(?:\+|or\s+more)?\s*(?:years|yrs)\b"
    for match in re.finditer(word_pattern, text, flags=re.IGNORECASE):
        years.append(word_values[match.group(1).lower()])
    return years


def extract_min_year_requirement(text: str) -> int | None:
    years = extract_min_year_requirements(text)
    return max(years) if years else None


def first_present(item: dict[str, Any], keys: list[str]) -> Any:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return value
    return None


def clean_company_name(item: dict[str, Any]) -> str:
    company_object = item.get("company_object") if isinstance(item.get("company_object"), dict) else {}
    company = first_present(item, ["company", "company_name", "company_name_or", "employer_name"])
    return str(company or company_object.get("name") or "").strip()


def clean_source_url(item: dict[str, Any]) -> str:
    value = select_job_url(item, "union").url
    return str(value or "").strip()


@dataclass(frozen=True)
class SelectedUrl:
    url: str
    kind: str


def clean_final_url(item: dict[str, Any]) -> str:
    return str(first_present(item, ["final_url"]) or "").strip()


def clean_provider_source_url(item: dict[str, Any]) -> str:
    return str(first_present(item, ["source_url", "url"]) or "").strip()


def clean_provider_url(item: dict[str, Any]) -> str:
    return str(first_present(item, ["apply_url", "job_url"]) or "").strip()


def select_job_url(item: dict[str, Any], url_mode: str = "union") -> SelectedUrl:
    final_url = clean_final_url(item)
    provider_source_url = clean_provider_source_url(item)
    provider_url = clean_provider_url(item)
    if url_mode == "final_only":
        return SelectedUrl(final_url, "final" if final_url else "missing")
    if url_mode == "source_only":
        if provider_source_url:
            return SelectedUrl(provider_source_url, "source")
        if provider_url:
            return SelectedUrl(provider_url, "provider")
        return SelectedUrl("", "missing")
    if final_url:
        return SelectedUrl(final_url, "final")
    if provider_source_url:
        return SelectedUrl(provider_source_url, "source")
    if provider_url:
        return SelectedUrl(provider_url, "provider")
    return SelectedUrl("", "missing")


def should_skip_company(item: dict[str, Any], provider_config: dict[str, Any]) -> bool:
    if str(provider_config.get("company_mode") or "boost") != "only":
        return False
    names = [value.lower() for value in flatten_terms(provider_config.get("company_names"))]
    domains = [value.lower() for value in flatten_terms(provider_config.get("company_domains"))]
    if not names and not domains:
        return False
    company = clean_company_name(item).lower()
    all_urls = " ".join(
        value
        for value in [clean_final_url(item), clean_provider_source_url(item), clean_provider_url(item)]
        if value
    ).lower()
    name_match = any(name in company for name in names)
    domain_match = any(domain in all_urls for domain in domains)
    return not (name_match or domain_match)


def clean_location(item: dict[str, Any]) -> str | None:
    location = first_present(item, ["location", "location_name", "job_location"])
    if location:
        return str(location)
    city = item.get("city")
    country = item.get("country")
    pieces = [str(piece) for piece in [city, country] if piece]
    return ", ".join(pieces) if pieces else None


def clean_description(item: dict[str, Any]) -> str:
    description = first_present(item, ["description", "job_description", "summary"])
    if description:
        return re.sub(r"\s+", " ", str(description)).strip()
    parts = [
        first_present(item, ["job_title", "title"]),
        clean_company_name(item),
        clean_location(item),
        first_present(item, ["seniority", "remote", "date_posted"]),
    ]
    return " | ".join(str(part) for part in parts if part)


def build_tags(item: dict[str, Any]) -> list[str]:
    tags = ["theirstack"]
    for key in ["seniority", "employment_status", "remote"]:
        value = item.get(key)
        if value not in (None, ""):
            tags.append(str(value).lower().replace(" ", "_"))
    technology_slugs = item.get("technology_slugs") or []
    if isinstance(technology_slugs, list):
        tags.extend(str(slug).lower().replace(" ", "_") for slug in technology_slugs[:10])
    return sorted(set(tags))


def parse_theirstack_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        try:
            return datetime.strptime(str(value), "%Y-%m-%d")
        except ValueError:
            return None


def parse_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except Exception:
        return None


def write_raw_jobs_csv(path: Path, jobs: list[RawJob]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "title",
        "company",
        "location",
        "source_name",
        "source_url",
        "min_years_required",
        "posted_date",
        "description_length",
        "description_quality_issues",
        "description",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for job in jobs:
            writer.writerow({
                "title": job.title,
                "company": job.company,
                "location": job.location or "",
                "source_name": job.source_name,
                "source_url": job.source_url,
                "min_years_required": job.min_years_required or "",
                "posted_date": job.posted_date.isoformat() if job.posted_date else "",
                "description_length": len(job.description or ""),
                "description_quality_issues": "|".join(description_quality_issues(job.description)),
                "description": job.description,
            })


def render_raw_jobs_markdown(jobs: list[RawJob], max_results: int | None = None) -> str:
    selected = sort_review_jobs(jobs)
    if max_results is not None:
        selected = selected[:max(1, max_results)]
    lines = [
        "# Raw Parsed Jobs",
        "",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Results: {len(selected)}",
        "",
        "These are parsed and deduplicated provider jobs before basic filters, DB verification, scoring, or LLM evaluation.",
        "",
    ]
    if not selected:
        lines.append("No parsed raw jobs found.")
        return "\n".join(lines)
    for index, job in enumerate(selected, start=1):
        lines.extend(
            [
                f"## {index}. {job.title} - {job.company}",
                f"Posted: {job.posted_date.isoformat() if job.posted_date else 'Unknown'}",
                f"Location: {job.location or 'Unknown'}",
                f"Source: {job.source_name}",
                f"Link: {job.source_url}",
                f"Minimum years required: {job.min_years_required if job.min_years_required is not None else 'Unknown'}",
                f"Description length: {len(job.description or '')}",
            ]
        )
        excerpt = make_review_excerpt(job.description)
        if excerpt:
            lines.extend(["", "JD excerpt:", f"> {excerpt}"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def sort_review_jobs(jobs: list[RawJob]) -> list[RawJob]:
    def sort_key(job: RawJob) -> float:
        if not job.posted_date:
            return 0.0
        value = job.posted_date
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()

    return sorted(
        jobs,
        key=sort_key,
        reverse=True,
    )


def write_review_jobs_csv(path: Path, jobs: list[RawJob], max_results: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    selected = sort_review_jobs(jobs)
    if max_results is not None:
        selected = selected[:max(1, max_results)]
    fieldnames = [
        "rank",
        "title",
        "company",
        "location",
        "posted_date",
        "source_name",
        "source_url",
        "min_years_required",
        "description_length",
        "description_excerpt",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for rank, job in enumerate(selected, start=1):
            writer.writerow(
                {
                    "rank": rank,
                    "title": job.title,
                    "company": job.company,
                    "location": job.location or "",
                    "posted_date": job.posted_date.isoformat() if job.posted_date else "",
                    "source_name": job.source_name,
                    "source_url": job.source_url,
                    "min_years_required": job.min_years_required or "",
                    "description_length": len(job.description or ""),
                    "description_excerpt": make_review_excerpt(job.description),
                }
            )


def render_review_markdown(jobs: list[RawJob], max_results: int | None = None) -> str:
    selected = sort_review_jobs(jobs)
    if max_results is not None:
        selected = selected[:max(1, max_results)]
    lines = [
        "# Raw Jobs",
        "",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Results: {len(selected)}",
        "",
        "These are deduplicated and basic-filtered leads before DB verification, scoring, or LLM evaluation.",
        "",
    ]
    if not selected:
        lines.extend([
            "No jobs survived the provider policy filters.",
            "",
            "Check the raw API archive for the unfiltered provider output.",
        ])
        return "\n".join(lines)
    for index, job in enumerate(selected, start=1):
        lines.extend(
            [
                f"## {index}. {job.title} - {job.company}",
                f"Posted: {job.posted_date.isoformat() if job.posted_date else 'Unknown'}",
                f"Location: {job.location or 'Unknown'}",
                f"Link: {job.source_url}",
                f"Minimum years required: {job.min_years_required if job.min_years_required is not None else 'Unknown'}",
            ]
        )
        excerpt = make_review_excerpt(job.description)
        if excerpt:
            lines.extend(["", "JD excerpt:", f"> {excerpt}"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def make_review_excerpt(description: str, limit: int = 420) -> str:
    text = re.sub(r"\s+", " ", description or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def write_json(path: Path, payload: Any) -> None:
    """Atomically save JSON while tolerating short-lived Windows file locks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, indent=2, ensure_ascii=True)
    temporary_path: Path | None = None

    try:
        # Keep the temporary file beside the destination so os.replace() is an
        # atomic same-volume operation. Unlike opening the report in "w" mode,
        # this never truncates a previously successful report before the new
        # payload is safely on disk.
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())

        for attempt in range(6):
            try:
                os.replace(temporary_path, path)
                return
            except OSError:
                if attempt == 5:
                    raise
                # Antivirus and indexing tools can briefly hold a report open
                # on Windows. Retry the final atomic swap without re-fetching
                # jobs or exposing a partially written JSON document.
                time.sleep(0.15 * (2**attempt))
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


CURSOR_STATE_VERSION = 1
FINGERPRINT_IGNORED_FIELDS = {
    "blur_company_data",
    "cursor",
    "discovered_at_gte",
    "discovered_at_lte",
    "include_total_results",
    "job_id_not",
    "limit",
    "offset",
    "order_by",
    "page",
}
PREVIEW_UNSUPPORTED_COMPANY_FILTERS = {
    "company_domain_or",
    "company_id_or",
    "company_linkedin_url_or",
    "company_name_case_insensitive_or",
    "company_name_or",
    "company_name_partial_match_or",
}


@dataclass(frozen=True)
class QueryCursor:
    discovered_at: str
    boundary_job_ids: list[int | str]


class QueryCursorStore:
    """Small durable ledger for per-query TheirStack discovery cursors."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._payload = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": CURSOR_STATE_VERSION, "queries": {}}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": CURSOR_STATE_VERSION, "queries": {}}
        if not isinstance(payload, dict) or not isinstance(payload.get("queries"), dict):
            return {"version": CURSOR_STATE_VERSION, "queries": {}}
        return payload

    def get(self, query_payload: dict[str, Any]) -> QueryCursor | None:
        entry = self._payload["queries"].get(query_fingerprint(query_payload))
        if not isinstance(entry, dict) or not entry.get("discovered_at"):
            return None
        boundary_ids = entry.get("boundary_job_ids")
        return QueryCursor(
            discovered_at=str(entry["discovered_at"]),
            boundary_job_ids=list(boundary_ids) if isinstance(boundary_ids, list) else [],
        )

    def update_from_items(
        self,
        query_payload: dict[str, Any],
        items: Iterable[dict[str, Any]],
    ) -> bool:
        query_key = query_fingerprint(query_payload)
        previous = self.get(query_payload)
        update = cursor_from_items(items, previous=previous)
        if update is None:
            return False
        self._payload["queries"][query_key] = {
            "filters": canonical_query_filters(query_payload),
            "discovered_at": update.discovered_at,
            "boundary_job_ids": update.boundary_job_ids,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        return True

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._payload["version"] = CURSOR_STATE_VERSION
        self._payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        temporary = self.path.with_suffix(f"{self.path.suffix}.tmp")
        temporary.write_text(
            json.dumps(self._payload, indent=2, ensure_ascii=True),
            encoding="utf-8",
        )
        temporary.replace(self.path)


def _canonicalize(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _canonicalize(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        normalized = [_canonicalize(item) for item in value]
        return sorted(normalized, key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=True))
    return value


def canonical_query_filters(payload: dict[str, Any]) -> dict[str, Any]:
    return _canonicalize(
        {
            key: value
            for key, value in payload.items()
            if key not in FINGERPRINT_IGNORED_FIELDS
        }
    )


def query_fingerprint(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        canonical_query_filters(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def merge_job_ids(*groups: Iterable[int | str]) -> list[int | str]:
    result: list[int | str] = []
    seen: set[str] = set()
    for group in groups:
        for job_id in group:
            marker = str(job_id)
            if not marker or marker in seen:
                continue
            seen.add(marker)
            result.append(job_id)
    return result


def prepare_incremental_payload(
    payload: dict[str, Any],
    cursor: QueryCursor | None,
    *,
    additional_excluded_ids: Iterable[int | str] = (),
) -> dict[str, Any]:
    prepared = dict(payload)
    prepared["order_by"] = [{"field": "discovered_at", "desc": False}]
    excluded_ids: list[int | str] = []
    if cursor:
        prepared["discovered_at_gte"] = cursor.discovered_at
        excluded_ids.extend(cursor.boundary_job_ids)
    excluded_ids = merge_job_ids(
        prepared.get("job_id_not", []),
        excluded_ids,
        additional_excluded_ids,
    )
    if excluded_ids:
        prepared["job_id_not"] = excluded_ids
    else:
        prepared.pop("job_id_not", None)
    return prepared


def build_free_count_payload(payload: dict[str, Any]) -> dict[str, Any]:
    count_payload = dict(payload)
    count_payload.update(
        {
            "limit": 1,
            "offset": 0,
            "include_total_results": True,
            "blur_company_data": True,
        }
    )
    return count_payload


def supports_credit_free_count(payload: dict[str, Any]) -> bool:
    return not any(payload.get(field) for field in PREVIEW_UNSUPPORTED_COMPANY_FILTERS)


def total_results_from_response(response: dict[str, Any]) -> int | None:
    metadata = response.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("total_results") is None:
        return None
    try:
        return max(0, int(metadata["total_results"]))
    except (TypeError, ValueError):
        return None


def allocate_credit_budget(demands: list[int | None], budget: int) -> list[int]:
    """Water-fill a hard credit ceiling, redistributing empty-query capacity."""

    budget = max(0, int(budget))
    allocations = [0 for _ in demands]
    remaining_needs = [budget if demand is None else max(0, int(demand)) for demand in demands]
    active = [index for index, need in enumerate(remaining_needs) if need > 0]
    remaining_budget = budget

    while active and remaining_budget > 0:
        share = max(1, remaining_budget // len(active))
        progressed = False
        for index in list(active):
            grant = min(share, remaining_needs[index], remaining_budget)
            if grant <= 0:
                continue
            allocations[index] += grant
            remaining_needs[index] -= grant
            remaining_budget -= grant
            progressed = True
            if remaining_budget == 0:
                break
        active = [index for index in active if remaining_needs[index] > 0]
        if not progressed:
            break

    return allocations


def _parse_discovered_at(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _format_discovered_at(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def cursor_from_items(
    items: Iterable[dict[str, Any]],
    *,
    previous: QueryCursor | None = None,
) -> QueryCursor | None:
    stamped_items: list[tuple[datetime, int | str]] = []
    for item in items:
        stamp = _parse_discovered_at(item.get("discovered_at"))
        job_id = item.get("id", item.get("job_id"))
        if stamp is not None and job_id not in (None, ""):
            stamped_items.append((stamp, job_id))
    if not stamped_items:
        return None

    newest = max(stamp for stamp, _ in stamped_items)
    previous_stamp = _parse_discovered_at(previous.discovered_at) if previous else None
    if previous and previous_stamp is not None and newest < previous_stamp:
        return previous
    boundary_ids = [job_id for stamp, job_id in stamped_items if stamp == newest]
    if previous and previous_stamp == newest:
        boundary_ids = merge_job_ids(previous.boundary_job_ids, boundary_ids)
    return QueryCursor(
        discovered_at=_format_discovered_at(newest),
        boundary_job_ids=merge_job_ids(boundary_ids),
    )

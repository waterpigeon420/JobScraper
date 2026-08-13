from __future__ import annotations

import json

from app.services.theirstack_incremental import (
    QueryCursor,
    QueryCursorStore,
    allocate_credit_budget,
    build_free_count_payload,
    cursor_from_items,
    prepare_incremental_payload,
    query_fingerprint,
    supports_credit_free_count,
    total_results_from_response,
)


def test_query_fingerprint_ignores_paging_and_cursor_fields() -> None:
    first = {
        "job_title_or": ["software engineer", "backend engineer"],
        "job_country_code_or": ["CA"],
        "limit": 30,
        "order_by": [{"field": "date_posted", "desc": True}],
    }
    second = {
        "job_country_code_or": ["CA"],
        "job_title_or": ["backend engineer", "software engineer"],
        "limit": 100,
        "discovered_at_gte": "2026-07-20T00:00:00Z",
        "job_id_not": [1, 2],
    }

    assert query_fingerprint(first) == query_fingerprint(second)


def test_query_fingerprint_changes_when_a_meaningful_filter_changes() -> None:
    base = {"job_title_or": ["software engineer"], "posted_at_max_age_days": 14}
    widened = {"job_title_or": ["software engineer"], "posted_at_max_age_days": 30}

    assert query_fingerprint(base) != query_fingerprint(widened)


def test_prepare_incremental_payload_uses_inclusive_cursor_and_small_boundary() -> None:
    prepared = prepare_incremental_payload(
        {"job_title_or": ["software engineer"], "limit": 30},
        QueryCursor("2026-07-20T12:00:00Z", [101, 102]),
        additional_excluded_ids=[102, 103],
    )

    assert prepared["discovered_at_gte"] == "2026-07-20T12:00:00Z"
    assert prepared["job_id_not"] == [101, 102, 103]
    assert prepared["order_by"] == [{"field": "discovered_at", "desc": False}]


def test_cursor_boundary_accumulates_jobs_with_the_same_timestamp() -> None:
    previous = QueryCursor("2026-07-20T12:00:00Z", [101])
    cursor = cursor_from_items(
        [
            {"id": 102, "discovered_at": "2026-07-20T12:00:00.000Z"},
            {"id": 99, "discovered_at": "2026-07-20T11:00:00Z"},
        ],
        previous=previous,
    )

    assert cursor is not None
    assert cursor.discovered_at == "2026-07-20T12:00:00Z"
    assert cursor.boundary_job_ids == [101, 102]


def test_cursor_never_regresses_during_an_explicit_backfill() -> None:
    previous = QueryCursor("2026-07-20T12:00:00Z", [101])
    cursor = cursor_from_items(
        [{"id": 99, "discovered_at": "2026-07-19T11:00:00Z"}],
        previous=previous,
    )

    assert cursor == previous


def test_cursor_store_round_trips_state(tmp_path) -> None:
    path = tmp_path / "query_cursors.json"
    query = {"job_title_or": ["software engineer"], "posted_at_max_age_days": 14}
    store = QueryCursorStore(path)

    changed = store.update_from_items(
        query,
        [{"id": 7, "discovered_at": "2026-07-20T12:34:56Z"}],
    )
    store.save()

    assert changed is True
    loaded = QueryCursorStore(path).get(query)
    assert loaded == QueryCursor("2026-07-20T12:34:56Z", [7])
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1


def test_free_count_payload_and_response_parsing() -> None:
    payload = build_free_count_payload({"job_title_or": ["software engineer"], "limit": 30})

    assert payload["limit"] == 1
    assert payload["include_total_results"] is True
    assert payload["blur_company_data"] is True
    assert total_results_from_response({"metadata": {"total_results": 42}}) == 42
    assert total_results_from_response({"metadata": {"total_results": None}}) is None
    assert supports_credit_free_count(payload) is True
    assert supports_credit_free_count({"company_domain_or": ["example.com"]}) is False


def test_credit_allocation_redistributes_empty_query_capacity() -> None:
    assert allocate_credit_budget([2, 100, 0, 4], 30) == [2, 24, 0, 4]
    assert allocate_credit_budget([2, 4, 0], 30) == [2, 4, 0]
    assert sum(allocate_credit_budget([None, 3, 100], 20)) == 20

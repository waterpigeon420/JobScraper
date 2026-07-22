from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.services.theirstack_jobs import (
    build_discard_report,
    build_theirstack_query,
    extract_min_year_requirement,
    format_discard_report,
    raw_jobs_from_theirstack_response,
    should_skip_theirstack_item,
    write_raw_jobs_csv,
)
from app.services.job_review_reports import experience_years_penalty


def test_build_theirstack_query_uses_filters_and_limit() -> None:
    config = {
        "theirstack": {
            "run_credit_budget": 50,
            "posted_at_max_age_days": 7,
            "roles": ["junior software engineer"],
            "country_codes": ["CA"],
            "location_patterns": ["Toronto"],
            "remote": True,
            "technology_keywords": ["python"],
            "technology_slugs": ["python"],
            "property_exists_and": ["final_url"],
            "job_description_pattern_not": [r"\b(?:7|8|10)\+?\s*(?:years|yrs)\b"],
            "blocked_title_terms": ["senior"],
            "blocked_domains": ["bebee.com"],
        }
    }

    query = build_theirstack_query(config, limit=25, excluded_job_ids=["job_1"])

    assert query.payload["limit"] == 25
    assert query.payload["posted_at_max_age_days"] == 7
    assert query.payload["job_title_or"] == ["junior software engineer"]
    assert query.payload["job_title_not"] == ["senior"]
    assert query.payload["job_country_code_or"] == ["CA"]
    assert query.payload["job_location_pattern_or"] == ["Toronto"]
    assert query.payload["remote"] is True
    assert query.payload["job_description_contains_or"] == ["python"]
    assert query.payload["job_technology_slug_or"] == ["python"]
    assert query.payload["job_description_pattern_not"] == [r"\b(?:7|8|10)\+?\s*(?:years|yrs)\b"]
    assert query.payload["url_domain_not"] == ["bebee.com"]
    assert query.payload["property_exists_and"] == ["final_url"]
    assert query.payload["job_id_not"] == ["job_1"]


def test_build_theirstack_query_leaves_borderline_years_out_of_upstream_exclusions() -> None:
    pattern = r"\b(?:7|8|10)\+?\s*(?:years|yrs)\b"

    query = build_theirstack_query(
        {
            "theirstack": {
                "roles": ["software engineer"],
                "job_description_pattern_not": [pattern],
            }
        },
        limit=10,
    )

    joined = " ".join(query.payload["job_description_pattern_not"])
    assert "7" in joined
    assert "8" in joined
    assert "10" in joined
    assert "5" not in joined
    assert "6" not in joined


def test_parser_converts_theirstack_job_to_raw_job() -> None:
    response = {
        "data": [
            {
                "job_title": "Junior Software Engineer",
                "company_object": {"name": "ExampleCo"},
                "location": "Toronto, ON",
                "description": "Build Python APIs with React dashboards.",
                "final_url": "https://example.com/jobs/1",
                "date_posted": datetime.now(timezone.utc).date().isoformat(),
                "remote": True,
                "technology_slugs": ["python", "react"],
            }
        ]
    }

    jobs = raw_jobs_from_theirstack_response(response, config={"theirstack": {"posted_at_max_age_days": 7}})

    assert len(jobs) == 1
    assert jobs[0].title == "Junior Software Engineer"
    assert jobs[0].company == "ExampleCo"
    assert jobs[0].source_url == "https://example.com/jobs/1"
    assert jobs[0].source_name == "TheirStack"
    assert "python" in jobs[0].tags


def test_parser_drops_missing_senior_and_stale_jobs() -> None:
    old_date = (datetime.now(timezone.utc) - timedelta(days=20)).date().isoformat()
    today = datetime.now(timezone.utc).date().isoformat()
    response = {
        "data": [
            {"job_title": "Junior Engineer", "company": "MissingUrl", "date_posted": today},
            {"job_title": "Senior Software Engineer", "company": "SeniorCo", "final_url": "https://example.com/2", "date_posted": today},
            {"job_title": "Junior Software Engineer", "company": "OldCo", "final_url": "https://example.com/3", "date_posted": old_date},
        ]
    }

    jobs = raw_jobs_from_theirstack_response(response, config={"theirstack": {"posted_at_max_age_days": 7}})

    assert jobs == []


def test_parser_can_preserve_policy_filtered_jobs_for_raw_review() -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    response = {
        "data": [
            {
                "job_title": "Senior Software Engineer",
                "company": "ExampleCo",
                "final_url": "https://example.com/senior",
                "date_posted": today,
            }
        ]
    }

    jobs = raw_jobs_from_theirstack_response(
        response,
        config={"theirstack": {"blocked_title_terms": ["senior"]}},
        apply_filters=False,
    )

    assert len(jobs) == 1
    assert jobs[0].title == "Senior Software Engineer"


def test_should_skip_closed_job() -> None:
    assert should_skip_theirstack_item(
        {"job_title": "Junior Software Engineer", "final_url": "https://example.com", "closed_at": "2026-06-01"},
        {},
    )


def test_parser_keeps_over_ceiling_years_as_auditable_reach() -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    response = {
        "data": [
            {
                "job_title": "Software Engineer",
                "company": "ReachCo",
                "description": "Requires 5+ years of experience building Python APIs.",
                "final_url": "https://example.com/reach",
                "date_posted": today,
            }
        ]
    }

    jobs = raw_jobs_from_theirstack_response(
        response,
        config={"experience": {"hard_max_years": 4}, "theirstack": {"posted_at_max_age_days": 7}},
    )

    assert len(jobs) == 1
    assert jobs[0].min_years_required == 5


def test_extract_min_year_requirement_uses_lower_bound_for_ranges() -> None:
    assert extract_min_year_requirement("Requires 3-5 years with Python.") == 3
    assert extract_min_year_requirement("Requires 5+ years with Python.") == 5


def test_experience_years_penalty_grows_with_gap() -> None:
    assert experience_years_penalty(None, 4) == 0
    assert experience_years_penalty(4, 4) == 0
    assert experience_years_penalty(5, 4) < experience_years_penalty(9, 4)
    assert experience_years_penalty(9, 4) == 35


def test_write_raw_jobs_csv_includes_expected_columns(tmp_path) -> None:
    response = {
        "data": [
            {
                "job_title": "Junior Software Engineer",
                "company": "ExampleCo",
                "location": "Toronto, ON",
                "description": "Backend APIs.",
                "final_url": "https://example.com/jobs/1",
                "date_posted": datetime.now(timezone.utc).date().isoformat(),
            }
        ]
    }
    jobs = raw_jobs_from_theirstack_response(response, config={"theirstack": {"posted_at_max_age_days": 7}})
    output = tmp_path / "jobs.csv"

    write_raw_jobs_csv(output, jobs)

    content = output.read_text(encoding="utf-8")
    assert "description_length" in content
    assert "description_quality_issues" in content
    assert "Junior Software Engineer" in content
    assert "https://example.com/jobs/1" in content


def test_discard_report_counts_every_removed_record_once() -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    response = {
        "data": [
            {"job_title": "Junior Engineer", "company": "MissingUrl", "date_posted": today},
            {
                "job_title": "Software Engineer",
                "company": "BlockedDomain",
                "final_url": "https://bebee.com/jobs/1",
                "date_posted": today,
            },
            {
                "job_title": "Senior Software Engineer",
                "company": "SeniorCo",
                "final_url": "https://example.com/senior",
                "date_posted": today,
            },
            {
                "job_title": "Software Engineer III",
                "company": "YearsCo",
                "final_url": "https://example.com/years",
                "description": "Requires 7+ years of experience building APIs.",
                "date_posted": today,
            },
            {
                "job_title": "Associate Software Engineer",
                "company": "LocationCo",
                "location": "United States",
                "final_url": "https://example.com/location",
                "date_posted": today,
            },
            {
                "job_title": "Backend Engineer",
                "final_url": "https://example.com/missing-company",
                "date_posted": today,
            },
            {
                "job_title": "Backend Engineer",
                "company": "DuplicateCo",
                "final_url": "https://example.com/duplicate",
                "description": "Build Python services.",
                "date_posted": today,
            },
            {
                "job_title": "Backend Engineer",
                "company": "DuplicateCo",
                "final_url": "https://example.com/duplicate",
                "description": "Build Python services with APIs and dashboards.",
                "date_posted": today,
            },
            {
                "job_title": "Junior Software Engineer",
                "company": "SurvivorCo",
                "final_url": "https://example.com/survivor",
                "description": "Build Python APIs.",
                "date_posted": today,
            },
        ]
    }
    config = {
        "locations": {"exclude": ["United States"]},
        "experience": {"hard_max_years": 4},
        "theirstack": {
            "posted_at_max_age_days": 7,
            "blocked_domains": ["bebee.com"],
            "blocked_title_terms": ["senior"],
        },
    }

    report = build_discard_report([response], config=config)

    assert report["records_returned_by_api"] == 9
    assert report["counts"]["missing_url"] == 1
    assert report["counts"]["blocked_domain"] == 1
    assert report["counts"]["seniority_title"] == 1
    assert report["counts"]["max_years_exceeded"] == 0
    assert report["counts"]["location"] == 1
    assert report["counts"]["missing_title_or_company"] == 1
    assert report["counts"]["duplicate"] == 1
    assert report["survived"] == 3
    assert report["accounted"] == report["records_returned_by_api"]
    assert report["unaccounted"] == 0
    assert "max_years_exceeded" not in report["samples"]
    assert "killed by: duplicate" in format_discard_report(report)

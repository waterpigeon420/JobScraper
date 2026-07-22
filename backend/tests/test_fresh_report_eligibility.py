from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.services.fresh_report_service import freshness_for_job, senior_role_signals


def test_senior_role_signals_ignore_generic_staff_boilerplate() -> None:
    signals = senior_role_signals(
        "Machine Learning Engineer/Scientist",
        "Staff - Non Union. Job category: scientific engineering, level A.",
        ["senior", "staff", "principal", "manager"],
    )

    assert signals == []


def test_senior_role_signals_detect_senior_engineering_role() -> None:
    signals = senior_role_signals(
        "Software Engineer",
        "We are seeking a Staff Software Engineer to lead architecture.",
        ["senior", "staff", "principal", "manager"],
    )

    assert "staff software engineer" in signals


def test_freshness_prefers_posted_date_over_first_seen() -> None:
    now = datetime.now(timezone.utc)
    job = SimpleNamespace(
        posted_date=now - timedelta(days=5),
        first_seen=now - timedelta(minutes=10),
    )

    age_hours, source, _ = freshness_for_job(job, now)

    assert source == "posted_date"
    assert age_hours == 120

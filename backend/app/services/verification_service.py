import httpx
from html.parser import HTMLParser
from datetime import datetime, timezone
from app.scrapers.base import RawJob
from app.config import get_settings

settings = get_settings()

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; JobScout/0.1 personal-use)"}

EXPIRED_JOB_MARKERS = [
    "no longer accepting applications",
    "no longer available",
    "job is no longer available",
    "job has expired",
    "position has been filled",
    "posting has expired",
    "this job has closed",
    "this position is closed",
    "applications are closed",
    "not accepting applications",
]


class VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth and data.strip():
            self.parts.append(data.strip())


def extract_visible_text(html: str) -> str:
    parser = VisibleTextParser()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())


def description_quality_issues(description: str) -> list[str]:
    text = " ".join((description or "").split())
    issues = []
    if len(text) < 800:
        issues.append("very_short")
    elif len(text) < 1200:
        issues.append("short")
    if text.endswith(("...", "…", ",", ";", ":", "-", "–", "—")):
        issues.append("suspicious_ending")
    return issues


class JobVerifier:
    """
    Verifies scraped jobs before they enter the database.
    Every job must pass URL reachability and basic content checks.
    """

    async def check_url_reachable(self, url: str) -> bool:
        """HEAD request — must return 2xx or 3xx (some sites don't support HEAD, fallback to GET)."""
        try:
            async with httpx.AsyncClient(timeout=15, headers=HEADERS, follow_redirects=True) as client:
                r = await client.head(url)
                if r.status_code < 400:
                    return True
                # Some servers reject HEAD — try GET
                r = await client.get(url)
                return r.status_code < 400
        except Exception:
            return False

    async def fetch_source_page(self, job: RawJob) -> tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=20, headers=HEADERS, follow_redirects=True) as client:
                r = await client.get(job.source_url)
                if r.status_code >= 400:
                    return False, ""
                visible_text = extract_visible_text(r.text)
                page_text = visible_text.lower()
                if self.page_has_expired_marker(page_text):
                    return False, visible_text
                company_match = job.company.lower()[:30] in page_text
                title_words = [w for w in job.title.lower().split() if len(w) > 3]
                title_match = any(w in page_text for w in title_words[:3])
                return company_match or title_match, visible_text
        except Exception:
            return False, ""

    def page_has_expired_marker(self, page_text: str) -> bool:
        return any(marker in page_text for marker in EXPIRED_JOB_MARKERS)

    def check_freshness(self, job: RawJob) -> bool:
        """Returns True if the job is fresh enough to recommend."""
        if not job.posted_date:
            return True  # No date info — assume fresh
        now = datetime.now(timezone.utc)
        posted = job.posted_date
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        age_days = (now - posted).days
        return age_days <= settings.stale_job_days

    async def verify(self, job: RawJob) -> dict:
        """
        Full verification pipeline for a single job.
        Returns dict with 'passed' bool and 'reason' string.
        """
        if not job.source_url or not job.source_url.startswith("http"):
            return {"passed": False, "reason": "missing_or_invalid_url"}

        reachable = await self.check_url_reachable(job.source_url)
        if not reachable:
            return {"passed": False, "reason": "url_unreachable"}

        content_matches, source_text = await self.fetch_source_page(job)
        if not content_matches:
            return {"passed": False, "reason": "content_mismatch_or_expired"}

        fresh = self.check_freshness(job)
        description_issues = description_quality_issues(job.description)

        return {
            "passed": True,
            "is_stale": not fresh,
            "reason": "stale" if not fresh else "ok",
            "description_issues": description_issues,
            "source_text": source_text[:50000],
            "source_text_length": len(source_text),
        }


job_verifier = JobVerifier()

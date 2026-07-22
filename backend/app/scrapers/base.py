from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


class RawJob(BaseModel):
    title: str
    company: str
    location: Optional[str] = None
    description: str
    source_url: str
    source_name: str
    provider_job_id: Optional[str] = None
    final_url: Optional[str] = None
    provider_source_url: Optional[str] = None
    provider_url: Optional[str] = None
    selected_url_type: str = "unknown"
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    salary_currency: Optional[str] = None
    min_years_required: Optional[int] = None
    posted_date: Optional[datetime] = None
    tags: list[str] = Field(default_factory=list)
    raw_html: Optional[str] = None
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

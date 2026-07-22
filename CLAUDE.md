# CLAUDE.md — AI Job Scout Platform

## Project Overview

**AI Job Scout** is an intelligent job discovery and application tracking platform that scrapes real job postings from free data sources, matches them to a user's resume/transcript/preferences, and learns from user feedback to improve recommendations over time.

**Core principles:**
1. **Every job must be real.** Every listing must link to a verifiable source URL. The AI never fabricates jobs or application links — if a scrape fails verification, the job is discarded.
2. **Free data sources only.** No paid APIs, no free trials. Only truly free sources (public job boards, RSS feeds, open APIs, direct HTML scraping of public pages).
3. **Learn from feedback, but don't reward-hack.** The recommendation engine incorporates user accept/reject signals with exploration built in (epsilon-greedy or Thompson sampling) so it doesn't collapse into a narrow echo chamber.

---

## Tech Stack

### Backend — Python
- **Framework:** FastAPI (async)
- **AI/LLM:** Anthropic Claude API (`claude-sonnet-4-20250514`) via `anthropic` Python SDK
- **Scraping:** `httpx` + `beautifulsoup4` for HTML scraping, `feedparser` for RSS/Atom feeds
- **Anti-detection:** `curl_cffi` (free, impersonates real browsers — avoids Cloudflare blocks without proxies)
- **Resume Parsing:** `pdfplumber` or `pymupdf` for PDF text extraction; Claude for semantic parsing into structured profile
- **Embeddings:** `sentence-transformers` (all-MiniLM-L6-v2, free, local) for job ↔ profile similarity
- **Vector Store:** ChromaDB (local, free, no cloud dependency)
- **Database:** PostgreSQL via SQLAlchemy + Alembic migrations
- **Task Queue:** Celery + Redis for async scrape jobs
- **Auth:** JWT-based (same pattern as existing project)
- **Scheduler:** `celery-beat` for recurring scrape schedules

### Frontend — JavaScript
- **Framework:** React 18+ (Vite)
- **Styling:** Tailwind CSS
- **State Management:** Zustand
- **HTTP Client:** Axios with centralized API client
- **File Upload:** react-dropzone for resume/transcript uploads

### Infrastructure
- **Containerization:** Docker + docker-compose
- **Environment:** `.env` files, never commit secrets

---

## Free Data Sources — The Scraping Layer

This is the most critical piece. Every source must be **truly free** (no API key with credit card, no free trial, no paid tier required).

### Tier 1 — Structured / API-based (most reliable)
| Source | Method | Notes |
|---|---|---|
| **Hacker News "Who's Hiring"** | Scrape monthly HN thread via Algolia HN API (`hn.algolia.com/api/v1`) | Free, no auth. Monthly threads. Gold for startup/tech jobs. Parse each top-level comment as a posting. |
| **Remotive.com** | Public JSON API (`remotive.com/api/remote-jobs`) | Free, no auth, returns JSON. Remote jobs only. |
| **Arbeitnow** | Public API (`arbeitnow.com/api/job-board-api`) | Free, no key needed. EU-heavy but has NA jobs. |
| **GitHub Jobs (community mirrors)** | Various aggregators maintain free feeds | GitHub's official API shut down; community mirrors remain. |
| **Jobicy** | RSS feed (`jobicy.com/feed/newjob`) | Free RSS. Remote-focused. |
| **RemoteOK** | Public JSON (`remoteok.com/api`) | Free, rate-limited. Add `User-Agent` header. |
| **Indeed RSS** | RSS feeds by query (`indeed.com/rss?q=...&l=...`) | Free RSS endpoint, returns ~20 results per query. Rotate queries. |
| **LinkedIn (public job search)** | Scrape public job search results pages (no login) | Fragile — LinkedIn changes markup often. Use as supplementary, not primary. Use `curl_cffi` to avoid blocks. |
| **Canadian Job Bank** | Scrape `jobbank.gc.ca` search results | Public government site, no auth. Important for Canadian roles. |
| **USAJobs** | Public API (`developer.usajobs.gov`) | Free, requires email-based API key registration (no credit card). US gov jobs. |
| **Y Combinator Work at a Startup** | Scrape `workatastartup.com` | Public listings, no auth. Filter for YC companies. |

### Tier 2 — HTML Scraping (more fragile, needs maintenance)
| Source | Method | Notes |
|---|---|---|
| **Wellfound (AngelList)** | Scrape public startup job listings | Good for Series A/B startups. Pages are JS-rendered — may need to extract from embedded JSON/`__NEXT_DATA__`. |
| **BuiltIn** | Scrape `builtin.com/jobs` | Tech-focused, city-specific pages. |
| **Lever/Greenhouse job boards** | Scrape company career pages hosted on `jobs.lever.co/*` and `boards.greenhouse.io/*` | Thousands of companies use these. Crawl a curated list of company slugs. |
| **StackOverflow Jobs (archive)** | Historical data or redirect scraping | SO Jobs shut down but some aggregators mirror it. |
| **Company career pages directly** | Targeted scraping of specific companies' `/careers` pages | Maintain a curated list of target companies (user can add their own). |

### Tier 3 — Supplementary / Enrichment
| Source | Method | Notes |
|---|---|---|
| **Glassdoor** | Scrape public job listings + salary estimates | Heavy anti-bot. Use sparingly, `curl_cffi`, expect breakage. |
| **Google Jobs (SerpAPI-free workaround)** | Scrape Google search with `site:jobs.lever.co` or `intitle:engineer site:greenhouse.io` | Use `curl_cffi` + Google search URL. Rotate queries to avoid captchas. Not a primary source. |
| **RSS aggregators** | `jobsearcher.com`, `jooble.org` RSS | Free feeds that aggregate from multiple boards. |

### Scraping Architecture

```
backend/app/scrapers/
├── __init__.py
├── base.py              # BaseScraper ABC: scrape() → list[RawJob]
├── hn_hiring.py         # HN Who's Hiring (Algolia API)
├── remotive.py          # Remotive JSON API
├── remoteok.py          # RemoteOK JSON API
├── arbeitnow.py         # Arbeitnow API
├── indeed_rss.py        # Indeed RSS feeds
├── jobbank_gc.py        # Canadian Job Bank
├── usajobs.py           # USAJobs API
├── lever.py             # Lever job boards (HTML)
├── greenhouse.py        # Greenhouse boards (HTML)
├── wellfound.py         # Wellfound/AngelList (HTML/JSON)
├── linkedin_public.py   # LinkedIn public search (fragile)
├── workatastartup.py    # YC Work at a Startup
├── company_careers.py   # Custom company career page scraper
├── registry.py          # Scraper registry, health checks, enable/disable
└── dedup.py             # Cross-source deduplication (title + company + location fuzzy match)
```

**Critical rules for scrapers:**
1. Every scraper must return a `source_url` pointing to the **original listing page** the user can click to apply. If a scraper can't produce a valid source URL, that job is dropped.
2. Every scraper must set `source_name` (e.g., "Remotive", "HN Who's Hiring") so the UI can show provenance.
3. All scrapers must implement `health_check()` — a lightweight probe that returns whether the source is reachable and the expected format hasn't changed. Run health checks daily via celery-beat.
4. Scraper failures are logged but never block the system. If LinkedIn breaks (it will), the other sources keep flowing.
5. Deduplication runs after each scrape batch: fuzzy match on `(company_name, job_title, location)` with a similarity threshold. Keep the listing with the most complete data.
6. Respect `robots.txt` and add reasonable delays (1-3s between requests). We're building a personal tool, not a commercial scraper farm.
7. Rotate User-Agent strings. Use `curl_cffi`'s browser impersonation for sites with Cloudflare.

---

## Data Models

### RawJob (scraped, pre-verification)
```python
class RawJob(BaseModel):
    title: str
    company: str
    location: str | None           # "Remote", "Toronto, ON", etc.
    description: str               # Full job description text
    source_url: str                # MUST be a real, clickable URL
    source_name: str               # Which scraper found this
    salary_min: int | None
    salary_max: int | None
    salary_currency: str | None
    posted_date: datetime | None
    tags: list[str]                # e.g., ["python", "backend", "startup"]
    raw_html: str | None           # Original HTML for re-parsing if needed
    scraped_at: datetime
```

### Job (verified, stored in DB)
```python
class Job(SQLAlchemyBase):
    id: UUID
    title: str
    company: str
    location: str | None
    description_text: str
    description_embedding: Vector  # sentence-transformer embedding
    source_url: str                # Verified reachable
    source_name: str
    salary_min: int | None
    salary_max: int | None
    posted_date: datetime | None
    tags: list[str]                # Extracted + normalized
    is_active: bool                # Periodic re-check — mark inactive if source_url 404s
    first_seen: datetime
    last_seen: datetime
    created_at: datetime
```

### UserProfile (built from resume + transcript + preferences)
```python
class UserProfile(SQLAlchemyBase):
    id: UUID
    user_id: UUID
    resume_text: str               # Extracted from uploaded PDF
    transcript_text: str | None    # Extracted from uploaded transcript
    skills: list[str]              # Parsed by Claude from resume
    experience_years: float | None
    education: list[dict]          # [{degree, school, field, gpa}]
    preferred_roles: list[str]     # User-specified
    preferred_locations: list[str] # User-specified (including "Remote")
    preferred_company_stage: list[str]  # ["seed", "series_a", "series_b", "public"]
    salary_min: int | None
    deal_breakers: list[str]       # e.g., ["requires clearance", "no remote"]
    profile_embedding: Vector      # Embedding of full resume + prefs
    updated_at: datetime
```

### JobInteraction (feedback loop)
```python
class JobInteraction(SQLAlchemyBase):
    id: UUID
    user_id: UUID
    job_id: UUID
    action: str                    # "applied", "not_interested", "saved", "tier_acknowledged"
    tier_at_interaction: str       # What tier it was shown as
    match_score_at_interaction: float
    reason: str | None             # Optional user note on why not interested
    created_at: datetime
```

---

## Recommendation Engine

### Matching Pipeline

```
User Profile (embedding)
        ↓
ChromaDB similarity search → top N candidate jobs
        ↓
Claude re-ranking with full context (resume + job description + interaction history)
        ↓
Tier assignment
        ↓
Exploration injection (epsilon-greedy)
        ↓
Final ranked list served to UI
```

### Tier System

Claude assigns each recommended job to a tier based on the user's profile:

| Tier | Meaning | UI Treatment |
|---|---|---|
| **Apply Now** | Strong match — skills align, experience fits, no blockers | Green badge, top of list |
| **Good Fit — Stretch** | Mostly matches but 1-2 "nice to have" gaps | Blue badge, note which gaps |
| **Ambitious — Upskill** | Exciting role but needs specific skill development | Amber badge, list specific skills to build + free resource links |
| **Long Shot — Aspirational** | Dream role, significant gaps, but worth tracking | Gray badge, show gap analysis |

**Tier assignment prompt pattern:**
```
Given this user profile: {resume_summary, skills, experience}
And this job posting: {title, company, description, requirements}
And this interaction history: {last N accept/reject signals with reasons}

Classify into a tier and explain why. For "Ambitious" and "Long Shot" tiers,
list the specific skills/experience gaps and suggest concrete upskilling paths.

You MUST base your assessment only on what is explicitly stated in the job posting
and the user's resume. Do not infer or assume qualifications not present.
```

### Anti-Reward-Hacking: Exploration vs Exploitation

The system must not collapse into only showing "safe" recommendations the user always accepts:

1. **Epsilon-greedy exploration (ε = 0.15):** 15% of recommended jobs are drawn randomly from the candidate pool (outside the top-N similarity matches). This surfaces unexpected opportunities.
2. **Tier diversity quota:** Each recommendation batch must include jobs from at least 2 different tiers. Don't only show "Apply Now" — stretch and aspirational jobs drive career growth.
3. **Negative signal decay:** "Not interested" signals decay over time (half-life ~30 days). Preferences shift — don't permanently block a category because the user rejected 3 data engineering roles 2 months ago.
4. **Novelty bonus:** Jobs from companies/industries the user hasn't interacted with get a small score boost.
5. **Explicit randomization disclosure:** The UI should occasionally note "We're showing you some jobs outside your usual pattern to keep things fresh" when exploration kicks in.

### Learning from Feedback

```python
# Simplified feedback loop
def update_preferences(user_id: UUID, interaction: JobInteraction):
    """
    On each interaction:
    1. Log the interaction
    2. If enough data (50+ interactions), retrain a lightweight preference model
       (logistic regression on job embeddings → accept/reject)
    3. Update preference weights: skills emphasis, company stage preference,
       salary expectations, location flexibility
    4. Recalculate exploration rate (lower ε if user is consistently
       finding good matches, raise if they're rejecting everything)
    """
```

The preference model is intentionally simple (logistic regression or small MLP on job embeddings + features → P(apply)). It supplements, not replaces, the embedding similarity + Claude re-ranking pipeline.

---

## Job Verification Pipeline

**This is non-negotiable. No fabricated jobs.**

```python
class JobVerifier:
    """
    Every job must pass verification before being shown to the user.
    """

    async def verify(self, raw_job: RawJob) -> VerifiedJob | None:
        # 1. URL reachability — HEAD request to source_url, must return 2xx
        if not await self.check_url_reachable(raw_job.source_url):
            return None  # Dead link, drop it

        # 2. Content match — fetch the page, confirm the job title/company
        #    still appear on the page (prevents stale/redirected links)
        if not await self.verify_content_match(raw_job):
            return None

        # 3. Freshness — if posted_date is > 60 days ago, mark as stale
        #    (still store, but don't recommend)
        staleness = self.check_freshness(raw_job)

        # 4. Dedup — check against existing DB jobs
        existing = await self.find_duplicate(raw_job)
        if existing:
            # Update last_seen timestamp, merge any new data
            return self.merge_with_existing(existing, raw_job)

        return VerifiedJob(...)
```

**Periodic re-verification:** Celery-beat task runs daily, HEAD-requests all active jobs' source URLs. If a URL returns 404/410, mark `is_active = False`. If 3 consecutive checks fail, archive the job.

---

## Project Structure

```
job-scout/
├── CLAUDE.md
├── README.md
├── docker-compose.yml
├── .env.example
├── .gitignore
│
├── backend/
│   ├── pyproject.toml
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py                  # FastAPI app entrypoint
│   │   ├── config.py                # Settings via pydantic-settings
│   │   ├── dependencies.py
│   │   │
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   ├── router.py
│   │   │   ├── auth.py              # Login, register, JWT
│   │   │   ├── profile.py           # Resume/transcript upload, preferences
│   │   │   ├── jobs.py              # Job browsing, search, filtering
│   │   │   ├── interactions.py      # Mark applied/not interested/saved
│   │   │   ├── recommendations.py   # Get personalized job recommendations
│   │   │   ├── scraper_admin.py     # Scraper health, manual trigger (admin)
│   │   │   └── analytics.py         # Application stats, skill gap analysis
│   │   │
│   │   ├── models/
│   │   │   ├── __init__.py
│   │   │   ├── user.py
│   │   │   ├── profile.py           # UserProfile
│   │   │   ├── job.py               # Job (verified listings)
│   │   │   ├── interaction.py       # JobInteraction (feedback)
│   │   │   ├── scrape_log.py        # Scrape run metadata
│   │   │   └── preference_model.py  # Serialized model metadata
│   │   │
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   ├── auth.py
│   │   │   ├── profile.py
│   │   │   ├── job.py
│   │   │   ├── interaction.py
│   │   │   └── recommendation.py
│   │   │
│   │   ├── services/
│   │   │   ├── __init__.py
│   │   │   ├── auth_service.py
│   │   │   ├── profile_service.py       # Resume parsing via Claude, embedding
│   │   │   ├── recommendation_service.py # Matching pipeline + tier assignment
│   │   │   ├── feedback_service.py      # Process interactions, update preferences
│   │   │   ├── verification_service.py  # Job URL + content verification
│   │   │   ├── scrape_orchestrator.py   # Coordinates all scrapers, dedup, verify, store
│   │   │   └── analytics_service.py     # Skill gaps, application funnel stats
│   │   │
│   │   ├── scrapers/                # (see Scraping Architecture above)
│   │   │   ├── __init__.py
│   │   │   ├── base.py
│   │   │   ├── hn_hiring.py
│   │   │   ├── remotive.py
│   │   │   ├── remoteok.py
│   │   │   ├── arbeitnow.py
│   │   │   ├── indeed_rss.py
│   │   │   ├── jobbank_gc.py
│   │   │   ├── usajobs.py
│   │   │   ├── lever.py
│   │   │   ├── greenhouse.py
│   │   │   ├── wellfound.py
│   │   │   ├── linkedin_public.py
│   │   │   ├── workatastartup.py
│   │   │   ├── company_careers.py
│   │   │   ├── registry.py
│   │   │   └── dedup.py
│   │   │
│   │   ├── ai/
│   │   │   ├── __init__.py
│   │   │   ├── claude_client.py         # Anthropic API wrapper
│   │   │   ├── prompts.py               # System prompts for resume parsing, tier assignment, gap analysis
│   │   │   ├── embeddings.py            # sentence-transformers local embeddings
│   │   │   └── vector_store.py          # ChromaDB interface
│   │   │
│   │   ├── tasks/                   # Celery tasks
│   │   │   ├── __init__.py
│   │   │   ├── scrape_tasks.py          # Periodic scraping
│   │   │   ├── verification_tasks.py    # Periodic URL re-checks
│   │   │   └── model_tasks.py           # Preference model retraining
│   │   │
│   │   └── scripts/
│   │       ├── seed_scrapers.py         # Initial scrape run
│   │       └── add_company_list.py      # Add companies to career page scraper
│   │
│   └── tests/
│       ├── test_scrapers/
│       ├── test_services/
│       └── test_api/
│
├── frontend/
│   ├── package.json
│   ├── vite.config.js
│   ├── tailwind.config.js
│   ├── src/
│   │   ├── App.jsx
│   │   ├── main.jsx
│   │   ├── api/                     # API client
│   │   ├── stores/                  # Zustand stores
│   │   ├── pages/
│   │   │   ├── Dashboard.jsx        # Main job feed + recommendations
│   │   │   ├── Profile.jsx          # Resume upload, preferences, transcript
│   │   │   ├── JobDetail.jsx        # Full job view + apply/reject actions
│   │   │   ├── Applications.jsx     # Track applied jobs
│   │   │   ├── SkillGaps.jsx        # Upskilling recommendations
│   │   │   ├── Settings.jsx         # Account, scraper sources, preferences
│   │   │   └── Login.jsx
│   │   ├── components/
│   │   │   ├── JobCard.jsx          # Job preview card with tier badge
│   │   │   ├── TierBadge.jsx        # Color-coded tier indicator
│   │   │   ├── ResumeUpload.jsx
│   │   │   ├── SkillGapChart.jsx
│   │   │   ├── MatchScoreBar.jsx    # Visual match breakdown
│   │   │   ├── ExplorationNotice.jsx # "Showing you something different"
│   │   │   └── ApplicationFunnel.jsx
│   │   └── hooks/
│       └── index.html
│
└── data/
    ├── models/                      # Trained preference models
    └── company_lists/               # Curated company slug lists for Lever/Greenhouse
```

---

## Environment Variables

```env
# Database
DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/jobscout
SYNC_DATABASE_URL=postgresql://user:pass@localhost:5432/jobscout

# Redis
REDIS_URL=redis://localhost:6379/0

# Auth
JWT_SECRET=change-me-in-production
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=1440

# Anthropic
ANTHROPIC_API_KEY=your-anthropic-api-key

# Scraping
SCRAPE_INTERVAL_HOURS=6           # How often celery-beat triggers scrape runs
SCRAPE_REQUEST_DELAY_SECONDS=2    # Delay between requests per scraper
MAX_JOBS_PER_SCRAPE_SOURCE=100    # Cap per source per run
USER_AGENT_ROTATION=true

# USAJobs (free, just needs email registration)
USAJOBS_API_KEY=
USAJOBS_EMAIL=

# Verification
VERIFICATION_RECHECK_HOURS=24
STALE_JOB_DAYS=60

# Location
DEFAULT_SEARCH_LOCATIONS=Greater Toronto Area,Toronto ON,Mississauga ON,Remote
DEFAULT_SEARCH_RADIUS_KM=50

# Recommendation
EXPLORATION_RATE=0.15
MIN_INTERACTIONS_FOR_MODEL=50
NEGATIVE_SIGNAL_HALFLIFE_DAYS=30

# Vector Store
CHROMA_PERSIST_DIR=./chroma_data

# Frontend
VITE_API_URL=http://localhost:8000/api
```

---

## User Defaults

These are configurable defaults baked into the initial setup. The UI should expose a **Location Preferences** settings panel where the user can modify these at any time.

```python
# Default search location — used by all scrapers that support location filtering
DEFAULT_SEARCH_LOCATIONS = [
    "Greater Toronto Area, ON",
    "Toronto, ON",
    "Mississauga, ON",
    "Remote",  # Always include remote jobs
]

# Radius for location-based searches (where supported), in km
DEFAULT_SEARCH_RADIUS_KM = 50

# Location matching behavior:
# - Scrapers that support location params (Indeed RSS, JobBank, USAJobs) pass these directly
# - Scrapers without location filters (HN Hiring, Remotive) scrape everything,
#   then post-filter using location field matching against this list
# - "Remote" jobs always pass the filter regardless of location settings
```

The location selector in the UI should support:
- Multiple locations (e.g., GTA + Vancouver + Remote)
- Free-text entry with autocomplete
- A radius slider for location-based sources
- A "Remote only" toggle that overrides everything

---

## Key Implementation Notes

### Resume/Transcript Parsing
- User uploads PDF resume → `pdfplumber` extracts text → Claude parses into structured `UserProfile` (skills, experience, education, etc.)
- Transcript upload is optional. If provided, Claude extracts coursework, GPA, relevant courses → feeds into skill inference and "education fit" scoring.
- Claude prompt for parsing must be conservative: only extract what's explicitly stated. Don't infer skills not mentioned.
- Generate a profile embedding from the concatenation of: skills list + job title preferences + resume summary text.

### Job Recommendation Flow
1. User opens dashboard → frontend calls `GET /api/recommendations`
2. Backend: ChromaDB vector search (profile embedding → top 100 similar jobs where `is_active = True`)
3. Backend: If trained preference model exists, re-score candidates with P(apply) prediction
4. Backend: Claude re-ranks top 30 with full context (resume + job desc + recent interaction patterns)
5. Backend: Claude assigns tier to each of the top 20
6. Backend: Inject exploration jobs (ε * batch_size random jobs from outside top-100)
7. Backend: Enforce tier diversity (at least 2 tiers represented)
8. Return final ranked + tiered list to frontend

### Feedback Processing
- User clicks "Applied" → log interaction, boost similar jobs in future
- User clicks "Not Interested" → log interaction + optional reason, soft-penalize similar jobs (with decay)
- User clicks "Save for Later" → log, treat as weak positive signal
- After 50+ interactions, train/retrain preference model (logistic regression on job embeddings + features → binary applied/not_interested)
- Model stored as joblib artifact, loaded by recommendation service

### Anti-Fabrication Safeguards
1. **Claude never generates job listings.** It only re-ranks, classifies, and analyzes jobs that came from scrapers.
2. **Every job in the DB has a `source_url` and `source_name`.** These are set by scrapers, never by Claude.
3. **The verification pipeline is a hard gate.** No job enters the user-facing DB without passing URL + content checks.
4. **The UI always shows source attribution.** Every job card displays "Found on {source_name}" with a clickable link to the original posting.
5. **Claude's system prompt explicitly forbids fabrication:**
   ```
   You are a job matching assistant. You NEVER create, invent, or fabricate job listings.
   You ONLY work with jobs that have been scraped from real sources and verified.
   Every job you reference must have a source_url from the database.
   If you cannot find a good match, say so — do not make one up.
   ```

---

## Security Considerations
- All API endpoints (except auth) require valid JWT.
- Rate-limit scraper admin endpoints (prevent abuse).
- Never expose raw scraped HTML to the frontend. Serve sanitized text.
- Resume/transcript PDFs stored server-side, not accessible via public URL.
- Scraper User-Agent rotation to avoid blocks, but respect `robots.txt`.
- Don't store user passwords in plain text (bcrypt via `passlib`).

---

## Development Workflow

### Getting Started
```bash
# 1. Clone and set up backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp ../.env.example ../.env  # Fill in your keys

# 2. Start services
docker-compose up -d postgres redis

# 3. Run migrations
alembic upgrade head

# 4. Initial scrape (populates job DB)
python -m app.scripts.seed_scrapers

# 5. Start backend
uvicorn app.main:app --reload --port 8000

# 6. Start celery worker + beat (for recurring scrapes)
celery -A app.tasks worker --loglevel=info &
celery -A app.tasks beat --loglevel=info &

# 7. Set up frontend
cd ../frontend
npm install
npm run dev
```

### Running Tests
```bash
cd backend && pytest -v
cd frontend && npm test
```

---

## Priority Build Order

1. **Phase 1 — Foundation:** Project scaffold, DB models, auth, FastAPI app, React shell
2. **Phase 2 — Scraping Core:** Implement 3-4 reliable scrapers (HN Hiring, Remotive, RemoteOK, Indeed RSS), dedup, verification pipeline, celery-beat scheduling
3. **Phase 3 — Profile & Matching:** Resume upload + Claude parsing, embedding generation, ChromaDB vector search, basic recommendation endpoint
4. **Phase 4 — Job Feed UI:** Dashboard with job cards, tier badges, match scores, source attribution links, "Apply"/"Not Interested"/"Save" actions
5. **Phase 5 — Feedback Loop:** Interaction logging, preference model training, exploration injection, tier diversity enforcement
6. **Phase 6 — More Scrapers:** Add Lever, Greenhouse, Wellfound, Canadian Job Bank, USAJobs. Scraper health dashboard.
7. **Phase 7 — Skill Gap Analysis:** Claude-powered gap analysis for "Ambitious" tier jobs, upskilling resource suggestions, SkillGaps page
8. **Phase 8 — Polish:** Application tracking timeline, analytics dashboard, mobile responsiveness, scraper failure alerting

---

## Common Pitfalls to Avoid

- **Don't let Claude generate job listings.** It re-ranks and classifies. Scrapers produce jobs. This boundary is sacred.
- **Don't skip URL verification.** A single fabricated or dead link destroys user trust.
- **Don't rely on a single scraper.** Sources break constantly. Build redundancy from day one.
- **Don't over-engineer the ML model.** Logistic regression on embeddings is enough to start. The value is in the data loop, not model complexity.
- **Don't ignore exploration.** Pure exploitation = filter bubble = user misses great opportunities. Keep ε ≥ 0.10.
- **Don't scrape too aggressively.** 1-3s delays, respect robots.txt, rotate User-Agents. Getting IP-banned helps no one.
- **Don't store raw HTML you don't need.** It bloats the DB fast. Store extracted text + source URL.
- **Don't hardcode scraper selectors.** Use config files for CSS selectors / XPaths so they can be updated without code changes when sites change markup.
- **Don't show stale jobs.** The daily re-verification task is not optional. Dead links in the feed are worse than a smaller feed.
- **Don't forget the "why".** Every recommendation should be explainable — show the user why it matched, what tier it is, and what gaps exist. Opaque "83% match" numbers without breakdown are useless.

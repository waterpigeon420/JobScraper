# Job Scout

Personal job discovery and review app built around one pipeline:

- DeepSeek derives a search strategy from candidate materials.
- TheirStack supplies real job listings within a bounded credit budget.
- Deterministic filters verify, deduplicate, score, and persist jobs.
- The React review app reads the PostgreSQL ledger and records outcomes.

## Setup

Start PostgreSQL from the repository root:

```bash
docker compose up -d postgres
```

Set up the backend:

```bash
cd backend
python -m venv .venv
source .venv/Scripts/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-gpu.txt
alembic upgrade head
```

The activation command above is for Git Bash on Windows. In PowerShell, use
`.\.venv\Scripts\Activate.ps1` instead.

Copy `.env.example` to `.env`, then set:

```env
DEEPSEEK_API_KEY=
THEIRSTACK_API_KEY=
HF_TOKEN=hf_your_token_here
```

`requirements-gpu.txt` installs the CUDA 12.8 PyTorch wheel. The embedding
runtime automatically uses CUDA when an NVIDIA GPU is available; otherwise it
falls back to CPU. On a machine without an NVIDIA GPU, install the project
normally with `python -m pip install -e ".[dev]"`.

Configure candidate documents and hard constraints in
`data/search_preferences.toml`. Put resumes in `[materials].resume_paths` and
transcripts, project notes, or other context in `[materials].context_paths`.
DeepSeek generates role families, technologies, and scoring keywords from these
materials.

Optional role overrides can supplement the generated strategy:

```toml
[search_overrides]
additional_roles = ["developer tools engineer", "solutions engineer"]
```

## Run the pipeline

Preview the DeepSeek plan without using TheirStack credits:

```bash
cd backend
python -m app.scripts.daily_scout --config ../data/search_preferences.toml --plan-only
```

Fetch, evaluate, and store jobs:

```bash
python -m app.scripts.daily_scout --config ../data/search_preferences.toml --jobs 150 --max-results 30 --embed-score --llm-evaluate
```

`--jobs` is the maximum number of jobs TheirStack may return and therefore the
credit ceiling for the run. `--max-results` controls report length. Previously
seen TheirStack IDs are excluded unless `--include-seen` is supplied.

Each run:

1. generates a DeepSeek search strategy;
2. plans bounded TheirStack queries;
3. fetches and deduplicates listings;
4. applies freshness, location, and seniority constraints;
5. verifies source URLs and posting content;
6. optionally computes embedding and DeepSeek fit scores;
7. commits jobs, evaluations, and the run record to PostgreSQL;
8. writes diagnostic CSV, JSON, and Markdown reports under `data/reports`.

The seen-job state is updated only after the database transaction succeeds.

## Start the review app

Run the API from `backend` with the virtual environment active:

```bash
uvicorn app.main:app --reload --port 8000
```

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. The UI supports reviewing jobs and updating their
application and outcome statuses.

## Main outputs

- `data/reports/raw/query_plan.json`: generated strategy and TheirStack queries
- `data/reports/raw/api_response.json`: raw provider responses and errors
- `data/reports/csv/raw_jobs.csv`: filtered, deduplicated jobs
- `data/reports/csv/evaluated_jobs.csv`: DeepSeek evaluations
- `data/reports/md/all_jobs.md`: combined review report
- `data/reports/state/seen_jobs.json`: IDs excluded from future paid requests
- PostgreSQL: authoritative review ledger and job state

Keep `.env` private and never add live credentials to `.env.example`.

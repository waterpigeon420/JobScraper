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
materials. A missing or unreadable file prints a warning and is skipped.

### How materials reach the models

Tailored resumes mostly reword the same bullets, so the raw text of every file
is far too long and repetitive for a prompt. Instead, the planner and the
DeepSeek evaluator receive a compact, deduplicated profile:

1. Context documents come first, each capped at `max_context_chars`
   (default 20,000). `context_char_limits` overrides the cap per filename,
   e.g. to keep only a paper's abstract and introduction.
2. The first entry in `resume_paths` is included in full.
3. Each later resume adds only the bullets that are not near-duplicates of
   earlier ones (similarity below `resume_dedup_similarity`, default 0.6).
   Matching ignores PDF line wrapping and spacing differences.

```toml
[materials]
max_context_chars = 20000
context_char_limits = { "paper.pdf" = 3000 }
# resume_dedup_similarity = 0.6
```

Changing materials changes the profile hash, so the next run re-evaluates every
job with DeepSeek once instead of using cached evaluations.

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

### Embedding scores (`--embed-score`)

The embedding model (`all-MiniLM-L6-v2`) only reads about 256 tokens per input,
so whole resumes and job descriptions are never embedded directly:

- The deduplicated profile is split into chunks of about 600 characters.
- Each job description is split the same way, after removing images, links,
  and boilerplate such as benefits, equal-opportunity statements, and salary text.
- Each job chunk is matched to its most similar profile chunk. The job's
  similarity is the average of its best 60% of chunk matches, so leftover
  company-intro text does not drag the score down.
- Similarity is mapped linearly from `similarity_floor` (0 points) to
  `similarity_ceiling` (full `score_weight`) and added to the rule-based score.

```toml
[embeddings]
score_weight = 12
similarity_floor = 0.35
similarity_ceiling = 0.65
```

Chunk embeddings are cached in `data/cache/embeddings.json`.

### DeepSeek fit scores (`--llm-evaluate`)

DeepSeek reads the deduplicated profile and up to 9,000 characters of each
job description, then
returns a fit score, tier, recommended action, suggested resume, reasons,
watchouts, and missing evidence. Results are cached in
`data/cache/deepseek_job_evaluations.json`.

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

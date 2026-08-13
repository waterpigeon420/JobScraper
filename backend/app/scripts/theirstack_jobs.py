"""
Plan, fetch, and optionally import TheirStack job search results.

Examples:
    python -m app.scripts.theirstack_jobs auth-check
    python -m app.scripts.theirstack_jobs plan --config ../data/search_preferences.toml --limit 25
    python -m app.scripts.theirstack_jobs fetch --config ../data/search_preferences.toml --limit 25
    python -m app.scripts.theirstack_jobs review --raw-output ../data/reports/raw/api_response.json
    python -m app.scripts.theirstack_jobs import --raw-output ../data/reports/raw/api_response.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tomllib
from pathlib import Path

from app.services.theirstack_jobs import (
    TheirStackClient,
    build_theirstack_query,
    extract_job_items,
    raw_jobs_from_theirstack_response,
    write_json,
    write_raw_jobs_csv,
)
from app.services.theirstack_incremental import QueryCursorStore, prepare_incremental_payload


def find_repo_root(start: Path | None = None) -> Path:
    current = (start or Path.cwd()).resolve()
    for path in [current, *current.parents]:
        if (path / "backend").exists() and (path / "data").exists():
            return path
    return current


def load_report_config(config_path: Path | None) -> dict:
    if not config_path:
        return {}
    with config_path.open("rb") as f:
        return tomllib.load(f)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Use TheirStack Jobs API for isolated evaluation.")
    parser.add_argument("mode", choices=["auth-check", "plan", "fetch", "review", "import"], help="Operation to run.")
    parser.add_argument("--config", type=Path, default=Path("../data/search_preferences.toml"))
    parser.add_argument("--limit", type=int, default=None, help="Maximum jobs to request. Returned jobs consume credits.")
    parser.add_argument("--raw-output", type=Path, default=Path("../data/reports/raw/api_response.json"))
    parser.add_argument("--csv-output", type=Path, default=Path("../data/reports/csv/raw_jobs.csv"))
    parser.add_argument("--raw-md-output", type=Path, default=Path("../data/reports/md/raw_jobs.md"))
    parser.add_argument("--embedding-output", type=Path, default=Path("../data/reports/md/top_embedding_jobs.md"))
    parser.add_argument("--review-output", type=Path, default=None, help="Deprecated alias for --raw-md-output.")
    parser.add_argument("--review-csv-output", type=Path, default=None, help="Deprecated alias for --csv-output.")
    parser.add_argument("--evaluated-output", type=Path, default=Path("../data/reports/md/evaluated_jobs.md"))
    parser.add_argument("--evaluated-csv-output", type=Path, default=Path("../data/reports/csv/evaluated_jobs.csv"))
    parser.add_argument("--max-results", type=int, default=None, help="Maximum jobs to display in evaluated output. Raw jobs output is not capped.")
    parser.add_argument("--llm-evaluate", action="store_true", help="Evaluate review jobs with DeepSeek.")
    parser.add_argument("--llm-evaluate-limit", type=int, default=None, help="Optional safety cap for DeepSeek evaluations.")
    parser.add_argument(
        "--seen-file",
        type=Path,
        default=Path("../data/reports/state/seen_jobs.json"),
        help="Deprecated compatibility option; growing seen-ID files are no longer used.",
    )
    parser.add_argument(
        "--cursor-file",
        type=Path,
        default=Path("../data/reports/state/query_cursors.json"),
    )
    parser.add_argument("--ignore-seen", action="store_true", help="Temporarily bypass the query's discovered-at cursor.")
    return parser.parse_args()


def resolve_path(path: Path) -> Path:
    return path if path.is_absolute() else (Path.cwd() / path).resolve()


def try_write_csv(label: str, path: Path, writer) -> bool:
    try:
        writer(path)
        return True
    except PermissionError:
        print(f"Warning: could not write {label}; file is locked or permission denied: {path}")
        return False


async def main() -> None:
    args = parse_args()
    repo_root = find_repo_root()
    config_path = resolve_path(args.config)
    raw_output = resolve_path(args.raw_output)
    csv_output = resolve_path(args.csv_output)
    raw_md_output = resolve_path(args.raw_md_output)
    embedding_output = resolve_path(args.embedding_output)
    review_output = resolve_path(args.review_output) if args.review_output else None
    review_csv_output = resolve_path(args.review_csv_output) if args.review_csv_output else None
    evaluated_output = resolve_path(args.evaluated_output)
    evaluated_csv_output = resolve_path(args.evaluated_csv_output)
    cursor_file = resolve_path(args.cursor_file)
    config = load_report_config(config_path if config_path.exists() else None)

    if args.mode == "auth-check":
        from app.config import get_settings

        settings = get_settings()
        print(f"THEIRSTACK_API_KEY loaded: {bool(settings.theirstack_api_key)} length={len(settings.theirstack_api_key)}")
        query = build_theirstack_query(config, limit=1)
        print("Making a bounded 1-job TheirStack request to verify API access. This may consume up to 1 API credit.")
        client = TheirStackClient()
        response = await client.search_jobs(query.payload)
        jobs = raw_jobs_from_theirstack_response(response, config=config)
        print(f"TheirStack auth check succeeded; parsed {len(jobs)} job(s).")
        return

    query = build_theirstack_query(config, limit=args.limit)
    cursor_store = QueryCursorStore(cursor_file)
    cursor = None if args.ignore_seen else cursor_store.get(query.payload)
    request_payload = prepare_incremental_payload(query.payload, cursor)

    if args.mode == "plan":
        print("Planned TheirStack Jobs API request:")
        print(json.dumps(request_payload, indent=2, ensure_ascii=True))
        print("")
        print(f"Credit safety: this request can return up to {query.limit} job(s); TheirStack charges API credits per returned job.")
        print(
            "Duplicate safety: "
            + (f"resuming from {cursor.discovered_at}." if cursor else "no cursor exists yet; this is a bounded backfill.")
        )
        print("No API call was made.")
        return

    if args.mode == "fetch":
        print(f"Fetching up to {query.limit} TheirStack job(s). Returned jobs consume API credits.")
        client = TheirStackClient()
        response = await client.search_jobs(request_payload)
        jobs = raw_jobs_from_theirstack_response(response, config=config)
        write_json(raw_output, {
            "repo_root": str(repo_root),
            "query": request_payload,
            "response": response,
        })
        write_raw_jobs_csv(csv_output, jobs)
        if cursor_store.update_from_items(query.payload, extract_job_items(response)):
            cursor_store.save()
        print(f"Fetched response and parsed {len(jobs)} job(s).")
        print(f"Wrote raw response: {raw_output}")
        print(f"Wrote jobs CSV: {csv_output}")
        print(f"Updated query cursor: {cursor_file}")
        return

    if args.mode == "review":
        from app.scrapers.dedup import deduplicate
        from app.services.job_review_reports import (
            combine_reviews,
            render_reviewed_jobs_markdown,
            score_raw_jobs_with_embeddings,
            sort_by_embedding,
            sort_by_llm,
        )
        from app.services.theirstack_jobs import write_review_jobs_csv

        if not raw_output.exists():
            raise SystemExit(f"Raw output not found: {raw_output}")
        payload = json.loads(raw_output.read_text(encoding="utf-8"))
        pre_filter_jobs = []
        filtered_jobs = []
        if isinstance(payload.get("requests"), list):
            for request in payload["requests"]:
                if isinstance(request, dict):
                    response = request.get("response", {})
                    pre_filter_jobs.extend(
                        raw_jobs_from_theirstack_response(response, config=config, apply_filters=False)
                    )
                    filtered_jobs.extend(
                        raw_jobs_from_theirstack_response(response, config=config, apply_filters=True)
                    )
        else:
            response = payload.get("response", payload)
            pre_filter_jobs = raw_jobs_from_theirstack_response(response, config=config, apply_filters=False)
            filtered_jobs = raw_jobs_from_theirstack_response(response, config=config, apply_filters=True)

        pre_filter_jobs = deduplicate(pre_filter_jobs)
        filtered_jobs = deduplicate(filtered_jobs)
        embedded_jobs = score_raw_jobs_with_embeddings(filtered_jobs, config, repo_root)
        evaluations = []
        if args.llm_evaluate:
            from app.services.deepseek_job_evaluator import (
                evaluate_jobs_with_deepseek,
                write_evaluated_jobs_csv,
            )

            evaluations = await evaluate_jobs_with_deepseek(
                filtered_jobs,
                config,
                repo_root,
                limit=args.llm_evaluate_limit,
            )
        reviewed_jobs = combine_reviews(filtered_jobs, embedded_jobs, evaluations)
        recommended_reviewed_jobs = [
            item
            for item in reviewed_jobs
            if not item.llm or (item.llm.recommended_action != "skip" and not item.llm.dealbreaker)
        ]

        raw_md_output.parent.mkdir(parents=True, exist_ok=True)
        raw_md_output.write_text(
            render_reviewed_jobs_markdown(
                "All Jobs",
                reviewed_jobs,
                note="All deduplicated and basic-filtered jobs with embedding score and DeepSeek evaluation when enabled.",
            ),
            encoding="utf-8",
        )
        embedding_output.parent.mkdir(parents=True, exist_ok=True)
        embedding_output.write_text(
            render_reviewed_jobs_markdown(
                "Top Jobs By Embedding",
                sort_by_embedding(recommended_reviewed_jobs),
                max_results=args.max_results,
                note="Top jobs selected by local resume/job description embedding similarity.",
            ),
            encoding="utf-8",
        )
        try_write_csv("raw jobs CSV", csv_output, lambda path: write_review_jobs_csv(path, filtered_jobs))
        try_write_csv(
            "raw jobs CSV alias",
            review_csv_output,
            lambda path: write_review_jobs_csv(path, filtered_jobs),
        ) if review_csv_output else None
        if review_output:
            from app.services.theirstack_jobs import render_review_markdown

            review_output.parent.mkdir(parents=True, exist_ok=True)
            review_output.write_text(render_review_markdown(filtered_jobs), encoding="utf-8")
        if args.llm_evaluate:
            try_write_csv(
                "DeepSeek evaluated CSV",
                evaluated_csv_output,
                lambda path: write_evaluated_jobs_csv(path, evaluations, max_results=args.max_results),
            )
            evaluated_output.parent.mkdir(parents=True, exist_ok=True)
            evaluated_output.write_text(
                render_reviewed_jobs_markdown(
                    "Top Jobs By DeepSeek",
                    sort_by_llm(recommended_reviewed_jobs),
                    max_results=args.max_results,
                    note="Top jobs selected by DeepSeek fit evaluation.",
                ),
                encoding="utf-8",
            )
        print(
            f"Built manual review outputs from saved raw data: "
            f"{len(pre_filter_jobs)} unique raw job(s), {len(filtered_jobs)} after policy filters."
        )
        print(f"Wrote raw jobs CSV: {csv_output}")
        print(f"Wrote raw jobs Markdown: {raw_md_output}")
        print(f"Wrote top embedding report: {embedding_output}")
        if review_csv_output:
            print(f"Wrote raw jobs CSV alias: {review_csv_output}")
        if review_output:
            print(f"Wrote raw jobs Markdown alias: {review_output}")
        if args.llm_evaluate:
            print(f"Wrote DeepSeek evaluated CSV: {evaluated_csv_output}")
            print(f"Wrote DeepSeek evaluated report: {evaluated_output}")
        return

    if args.mode == "import":
        from app.database import AsyncSessionLocal
        from app.scrapers.dedup import deduplicate
        from app.services.job_store import upsert_job
        from app.services.verification_service import job_verifier

        if not raw_output.exists():
            raise SystemExit(f"Raw output not found: {raw_output}")
        payload = json.loads(raw_output.read_text(encoding="utf-8"))
        if isinstance(payload.get("requests"), list):
            raw_jobs = []
            for request in payload["requests"]:
                if isinstance(request, dict):
                    raw_jobs.extend(
                        raw_jobs_from_theirstack_response(request.get("response", {}), config=config)
                    )
        else:
            response = payload.get("response", payload)
            raw_jobs = raw_jobs_from_theirstack_response(response, config=config)
        raw_jobs = deduplicate(raw_jobs)

        stats = {"found": len(raw_jobs), "new": 0, "updated": 0, "skipped": 0, "failed": 0}
        async with AsyncSessionLocal() as db:
            for raw_job in raw_jobs:
                try:
                    verification = await job_verifier.verify(raw_job)
                    if not verification["passed"]:
                        stats["skipped"] += 1
                        continue
                    outcome = await upsert_job(db, raw_job, is_stale=verification.get("is_stale", False))
                    stats[outcome] = stats.get(outcome, 0) + 1
                except Exception:
                    await db.rollback()
                    stats["failed"] += 1

        print(
            "Imported TheirStack jobs: "
            f"{stats['found']} found, {stats['new']} new, {stats['updated']} updated, "
            f"{stats['skipped']} skipped, {stats['failed']} failed."
        )


if __name__ == "__main__":
    asyncio.run(main())

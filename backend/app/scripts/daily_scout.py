"""
Run the complete TheirStack scouting pipeline with DeepSeek query planning.

Example:
    python -m app.scripts.daily_scout --config ../data/search_preferences.toml --jobs 25 --max-results 15
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Plan, fetch, deduplicate, verify, score, and report TheirStack jobs."
    )
    parser.add_argument("--config", type=Path, default=Path("../data/search_preferences.toml"))
    parser.add_argument(
        "--credit-budget",
        "--jobs",
        dest="credit_budget",
        type=int,
        default=None,
        help="Maximum jobs TheirStack may return. Returned jobs consume TheirStack credits.",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=None,
        help="Maximum jobs to display in evaluated/scored outputs. Raw jobs output is not capped.",
    )
    parser.add_argument("--plan-only", action="store_true", help="Call the planner and print the plan without using TheirStack.")
    parser.add_argument("--include-shown", action="store_true")
    parser.add_argument("--include-seen", action="store_true", help="Temporarily bypass discovered-at cursors and fetch the configured posting window.")
    parser.add_argument("--no-mark-shown", action="store_true")
    parser.add_argument(
        "--url-mode",
        choices=["union", "final_only", "source_only"],
        default=None,
        help="Which TheirStack URL flavor to accept. Default comes from config, usually union.",
    )
    parser.add_argument(
        "--company-mode",
        choices=["boost", "only"],
        default=None,
        help="Whether target companies are additive boosts or an exclusive post-filter.",
    )
    parser.add_argument("--company", action="append", default=[], help="Target company name. Can be repeated.")
    parser.add_argument("--company-domain", action="append", default=[], help="Target company domain. Can be repeated.")
    parser.add_argument(
        "--embed-score",
        action="store_true",
        help="Keep local embedding scoring enabled. This is the default unless --no-embed-score is used.",
    )
    parser.add_argument("--no-embed-score", action="store_true")
    parser.add_argument(
        "--llm-evaluate",
        action="store_true",
        help="Ask DeepSeek to evaluate manual-review jobs against candidate materials.",
    )
    parser.add_argument(
        "--llm-evaluate-limit",
        type=int,
        default=None,
        help="Optional safety cap for DeepSeek evaluations. If omitted, all basic-filtered jobs are evaluated.",
    )
    parser.add_argument(
        "--seen-file",
        type=Path,
        default=Path("../data/reports/state/seen_jobs.json"),
        help="Deprecated compatibility option; growing seen-ID exclusion files are no longer used.",
    )
    parser.add_argument(
        "--cursor-file",
        type=Path,
        default=Path("../data/reports/state/query_cursors.json"),
        help="Per-query discovered-at cursor ledger.",
    )
    parser.add_argument("--report-output", type=Path, default=Path("../data/reports/md/top_embedding_jobs.md"))
    parser.add_argument(
        "--strategy-output",
        type=Path,
        default=Path("../data/reports/raw/search_strategy.json"),
    )
    parser.add_argument("--plan-output", type=Path, default=Path("../data/reports/raw/query_plan.json"))
    parser.add_argument("--raw-output", type=Path, default=Path("../data/reports/raw/api_response.json"))
    parser.add_argument(
        "--csv-output",
        type=Path,
        default=Path("../data/reports/csv/raw_jobs.csv"),
        help="Deduplicated and basic-filtered jobs before scoring or LLM evaluation.",
    )
    parser.add_argument(
        "--raw-md-output",
        type=Path,
        default=Path("../data/reports/md/all_jobs.md"),
        help="Markdown version of all deduplicated and basic-filtered jobs with embedding and DeepSeek evaluation.",
    )
    parser.add_argument(
        "--review-output",
        type=Path,
        default=None,
        help="Deprecated alias for raw Markdown review output. If omitted, only --raw-md-output is written.",
    )
    parser.add_argument(
        "--review-csv-output",
        type=Path,
        default=None,
        help="Deprecated alias for raw CSV review output. If omitted, only --csv-output is written.",
    )
    parser.add_argument(
        "--evaluated-output",
        type=Path,
        default=Path("../data/reports/md/top_deepseek_jobs.md"),
        help="DeepSeek-evaluated manual review Markdown output.",
    )
    parser.add_argument(
        "--evaluated-csv-output",
        type=Path,
        default=Path("../data/reports/csv/evaluated_jobs.csv"),
        help="DeepSeek-evaluated manual review CSV output.",
    )
    args = parser.parse_args()
    if args.embed_score and args.no_embed_score:
        parser.error("--embed-score and --no-embed-score cannot be used together.")
    return args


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
    started_at = datetime.now(timezone.utc)

    from app.scrapers.dedup import deduplicate
    from app.services.fresh_report_service import find_repo_root, load_report_config
    from app.services.theirstack_jobs import (
        TheirStackClient,
        build_discard_report,
        collect_job_ids,
        extract_job_items,
        format_discard_report,
        raw_jobs_from_theirstack_response,
        write_json,
        write_review_jobs_csv,
    )
    from app.services.theirstack_incremental import (
        QueryCursorStore,
        allocate_credit_budget,
        build_free_count_payload,
        prepare_incremental_payload,
        supports_credit_free_count,
        total_results_from_response,
    )
    from app.services.theirstack_query_planner import plan_theirstack_search
    from app.services.deepseek_job_evaluator import evaluate_jobs_with_deepseek, write_evaluated_jobs_csv
    from app.services.job_review_reports import (
        combine_reviews,
        render_reviewed_jobs_markdown,
        score_raw_jobs_with_embeddings,
        sort_by_embedding,
        sort_by_llm,
    )
    from app.database import AsyncSessionLocal
    from app.services.review_ledger import ScoutRunOptions, paths_payload, persist_scout_run

    repo_root = find_repo_root()
    config_path = resolve_path(args.config)
    config = load_report_config(config_path if config_path.exists() else None)
    provider_config = config.setdefault("theirstack", {})
    if args.url_mode:
        provider_config["url_mode"] = args.url_mode
    if args.company_mode:
        provider_config["company_mode"] = args.company_mode
    if args.company:
        provider_config["company_names"] = args.company
    if args.company_domain:
        provider_config["company_domains"] = args.company_domain
    cursor_file = resolve_path(args.cursor_file)
    strategy_output = resolve_path(args.strategy_output)
    plan_output = resolve_path(args.plan_output)
    raw_output = resolve_path(args.raw_output)
    csv_output = resolve_path(args.csv_output)
    raw_md_output = resolve_path(args.raw_md_output)
    review_output = resolve_path(args.review_output) if args.review_output else None
    review_csv_output = resolve_path(args.review_csv_output) if args.review_csv_output else None
    evaluated_output = resolve_path(args.evaluated_output)
    evaluated_csv_output = resolve_path(args.evaluated_csv_output)
    report_output = resolve_path(args.report_output)

    search_run = await plan_theirstack_search(
        config,
        repo_root=repo_root,
        run_credit_budget=args.credit_budget,
    )
    config = search_run.runtime_config
    if args.max_results is not None:
        config["max_results"] = max(1, args.max_results)
    planned = search_run.queries
    credit_budget = max(
        1,
        int(
            args.credit_budget
            or config.get("theirstack", {}).get("run_credit_budget")
            or sum(query.limit for query in planned)
            or 30
        ),
    )
    plan_payload = {
        "created_at": datetime.now().isoformat(),
        "total_credit_ceiling": credit_budget,
        "generated_strategy": search_run.strategy.as_dict(),
        "queries": [
            {"name": query.name, "rationale": query.rationale, "payload": query.payload}
            for query in planned
        ],
    }
    write_json(
        strategy_output,
        {
            "created_at": plan_payload["created_at"],
            "source": "DeepSeek analysis of configured candidate materials",
            **search_run.strategy.as_dict(),
        },
    )
    write_json(plan_output, plan_payload)
    print(json.dumps(plan_payload, indent=2, ensure_ascii=True))
    print(f"Saved generated search strategy: {strategy_output}")
    print(f"Saved planner query plan: {plan_output}")

    if args.plan_only:
        print("Plan-only mode: no TheirStack credits were used.")
        return

    client = TheirStackClient()
    include_seen = bool(args.include_seen or args.include_shown)
    cursor_store = QueryCursorStore(cursor_file)
    sizing_results: list[dict] = []
    demands: list[int | None] = []
    incremental_payloads: list[dict] = []
    for query in planned:
        cursor = None if include_seen else cursor_store.get(query.payload)
        incremental_payload = prepare_incremental_payload(query.payload, cursor)
        incremental_payloads.append(incremental_payload)
        if not supports_credit_free_count(incremental_payload):
            demands.append(None)
            sizing_results.append(
                {
                    "name": query.name,
                    "total_results": None,
                    "cursor": cursor.discovered_at if cursor else None,
                    "error": "Free sizing skipped because preview mode is unavailable for company filters.",
                }
            )
            continue
        count_payload = build_free_count_payload(incremental_payload)
        try:
            count_response = await client.search_jobs(count_payload)
            demand = total_results_from_response(count_response)
            demands.append(demand)
            sizing_results.append(
                {
                    "name": query.name,
                    "total_results": demand,
                    "cursor": cursor.discovered_at if cursor else None,
                    "error": None,
                }
            )
        except Exception as exc:
            demands.append(None)
            sizing_results.append(
                {
                    "name": query.name,
                    "total_results": None,
                    "cursor": cursor.discovered_at if cursor else None,
                    "error": str(exc) or repr(exc),
                }
            )
            print(f"Free sizing failed for {query.name!r}; using a conservative allocation.")
        await asyncio.sleep(0.3)

    allocations = allocate_credit_budget(demands, credit_budget)
    for sizing, allocation in zip(sizing_results, allocations):
        sizing["allocated_credits"] = allocation
    plan_payload["credit_allocation"] = {
        "method": "free-count-water-fill",
        "budget": credit_budget,
        "allocated": sum(allocations),
        "queries": sizing_results,
    }
    plan_payload["queries"] = [
        {
            "name": query.name,
            "rationale": query.rationale,
            "payload": {**payload, "limit": allocation},
        }
        for query, payload, allocation in zip(planned, incremental_payloads, allocations)
    ]
    write_json(plan_output, plan_payload)

    run_seen_ids: set[str] = set()
    run_provider_items: list[dict] = []
    cursor_batches: list[tuple[dict, list[dict]]] = []
    responses: list[dict] = []
    provider_record_count = 0
    pre_filter_jobs = []
    filtered_jobs = []
    for query, incremental_payload, allocation in zip(planned, incremental_payloads, allocations):
        if allocation <= 0:
            print(f"Skipping {query.name!r}; the free count found no matching jobs.")
            continue
        cursor = None if include_seen else cursor_store.get(query.payload)
        payload = prepare_incremental_payload(
            incremental_payload,
            cursor,
            additional_excluded_ids=sorted(run_seen_ids),
        )
        payload["limit"] = allocation
        payload["include_total_results"] = False
        payload.pop("blur_company_data", None)
        print(f"Fetching {query.name!r}, up to {allocation} job(s).")
        try:
            response = await client.search_jobs(payload)
        except Exception as exc:
            error_message = str(exc) or repr(exc)
            responses.append(
                {
                    "name": query.name,
                    "rationale": query.rationale,
                    "query": payload,
                    "error": error_message,
                    "error_type": type(exc).__name__,
                }
            )
            write_json(
                raw_output,
                {
                    "created_at": datetime.now().isoformat(),
                    "plan": plan_payload,
                    "requests": responses,
                    "partial": True,
                },
            )
            print(f"Query {query.name!r} failed and was skipped: {type(exc).__name__}: {error_message}")
            await asyncio.sleep(0.3)
            continue
        await asyncio.sleep(0.3)
        responses.append(
            {"name": query.name, "rationale": query.rationale, "query": payload, "response": response}
        )
        response_items = extract_job_items(response)
        checkpoint_items = list(response_items)
        if len(response_items) < allocation:
            # This query drained after excluding jobs returned by earlier queries.
            # Including those earlier items lets an overlapping query advance too;
            # their IDs are retained only if they share its final cursor boundary.
            checkpoint_items.extend(run_provider_items)
        cursor_batches.append((query.payload, checkpoint_items))
        run_provider_items.extend(response_items)
        provider_record_count += len(response_items)
        pre_filter_jobs.extend(
            raw_jobs_from_theirstack_response(response, config=config, apply_filters=False)
        )
        filtered_jobs.extend(
            raw_jobs_from_theirstack_response(response, config=config, apply_filters=True)
        )
        run_seen_ids.update(collect_job_ids(response))
        write_json(
            raw_output,
            {
                "created_at": datetime.now().isoformat(),
                "plan": plan_payload,
                "requests": responses,
                "partial": True,
            },
        )

    pre_filter_jobs = deduplicate(pre_filter_jobs)
    filtered_jobs = deduplicate(filtered_jobs)
    discard_report = build_discard_report(
        [
            response_payload["response"]
            for response_payload in responses
            if isinstance(response_payload.get("response"), dict)
        ],
        config=config,
    )
    write_json(
        raw_output,
        {
            "created_at": datetime.now().isoformat(),
            "plan": plan_payload,
            "requests": responses,
            "discard_report": discard_report,
        },
    )
    report_limit = int(config["max_results"]) if config.get("max_results") else None
    embedding_enabled = not args.no_embed_score
    embedded_jobs = score_raw_jobs_with_embeddings(filtered_jobs, config, repo_root) if embedding_enabled else []
    evaluations = []
    if args.llm_evaluate:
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
            note=(
                "All deduplicated and basic-filtered jobs. Includes embedding score "
                "and DeepSeek evaluation when enabled."
            ),
        ),
        encoding="utf-8",
    )
    try_write_csv("raw jobs CSV", csv_output, lambda path: write_review_jobs_csv(path, filtered_jobs))
    if review_csv_output:
        try_write_csv("raw jobs CSV alias", review_csv_output, lambda path: write_review_jobs_csv(path, filtered_jobs))
    if review_output:
        review_output.parent.mkdir(parents=True, exist_ok=True)
        review_output.write_text(
            render_reviewed_jobs_markdown("All Jobs", reviewed_jobs),
            encoding="utf-8",
        )

    if args.llm_evaluate:
        try_write_csv(
            "DeepSeek evaluated CSV",
            evaluated_csv_output,
            lambda path: write_evaluated_jobs_csv(path, evaluations, max_results=report_limit),
        )
        evaluated_output.parent.mkdir(parents=True, exist_ok=True)
        evaluated_output.write_text(
            render_reviewed_jobs_markdown(
                "Top Jobs By DeepSeek",
                sort_by_llm(recommended_reviewed_jobs),
                max_results=report_limit,
                note="Top jobs selected by DeepSeek fit evaluation.",
            ),
            encoding="utf-8",
        )

    if embedding_enabled:
        report_output.parent.mkdir(parents=True, exist_ok=True)
        report_output.write_text(
            render_reviewed_jobs_markdown(
                "Top Jobs By Embedding",
                sort_by_embedding(recommended_reviewed_jobs),
                max_results=report_limit,
                note="Top jobs selected by local resume/job description embedding similarity.",
            ),
            encoding="utf-8",
        )

    output_paths = paths_payload(
        {
            "raw_api": raw_output,
            "raw_jobs_csv": csv_output,
            "all_jobs_md": raw_md_output,
            "top_deepseek_md": evaluated_output if args.llm_evaluate else None,
            "top_deepseek_csv": evaluated_csv_output if args.llm_evaluate else None,
            "top_embedding_md": report_output if embedding_enabled else None,
            "query_plan": plan_output,
            "strategy": strategy_output,
        }
    )
    async with AsyncSessionLocal() as session:
        run = await persist_scout_run(
            session,
            started_at=started_at,
            reviewed_jobs=reviewed_jobs,
            query_plan=plan_payload,
            output_paths=output_paths,
            options=ScoutRunOptions(
                jobs_requested=credit_budget,
                provider_records=provider_record_count,
                raw_jobs_count=len(pre_filter_jobs),
                filtered_jobs_count=len(filtered_jobs),
                url_mode=str(config.get("theirstack", {}).get("url_mode") or "union"),
                company_mode=str(config.get("theirstack", {}).get("company_mode") or "boost"),
                freshness_days=config.get("theirstack", {}).get("posted_at_max_age_days"),
                include_seen=include_seen,
                company_names=config.get("theirstack", {}).get("company_names") or [],
                company_domains=config.get("theirstack", {}).get("company_domains") or [],
                discard_report=discard_report,
            ),
        )
    if not args.no_mark_shown:
        cursor_changed = False
        for query_payload, response_items in cursor_batches:
            cursor_changed = cursor_store.update_from_items(query_payload, response_items) or cursor_changed
        if cursor_changed:
            cursor_store.save()

    print(
        f"Pipeline complete: {provider_record_count} provider records, "
        f"{len(pre_filter_jobs)} structurally usable and unique, "
        f"{len(filtered_jobs)} after basic filters, "
        f"{len(reviewed_jobs)} in the all-jobs report."
    )
    print(format_discard_report(discard_report))
    print(
        f"Embedding scoring {'enabled' if embedding_enabled else 'disabled'}; "
        f"DeepSeek evaluation {'enabled' if args.llm_evaluate else 'disabled'}."
    )
    if args.llm_evaluate:
        cached_count = sum(1 for item in evaluations if item.cached)
        error_count = sum(1 for item in evaluations if item.error)
        print(
            f"DeepSeek fit evaluation: {len(evaluations)} job(s), "
            f"{cached_count} cached, {error_count} error(s)."
        )
    print(f"Final report cap: {config.get('max_results', 10)}")
    print(f"Raw API archive: {raw_output}")
    print(f"Raw jobs CSV: {csv_output}")
    print(f"Raw jobs Markdown: {raw_md_output}")
    if review_csv_output:
        print(f"Raw jobs CSV alias: {review_csv_output}")
    if review_output:
        print(f"Raw jobs Markdown alias: {review_output}")
    if args.llm_evaluate:
        print(f"DeepSeek evaluated CSV: {evaluated_csv_output}")
        print(f"DeepSeek evaluated report: {evaluated_output}")
    if embedding_enabled:
        print(f"Top embedding report: {report_output}")
    print(f"Ledger run saved: {run.id}")
    print(f"Query cursor state: {cursor_file}")


if __name__ == "__main__":
    asyncio.run(main())

"""
Generate a Markdown report of fresh job matches.

Example:
    python -m app.scripts.fresh_jobs --config ../data/search_preferences.toml
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Find fresh job matches and print a Markdown report.")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to TOML preferences file. Defaults to built-in settings.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional Markdown output path. If omitted, prints to stdout.",
    )
    parser.add_argument(
        "--scored-csv-output",
        type=Path,
        default=Path("../data/reports/theirstack_jobs_scored.csv"),
        help="CSV output path for the scored final matches.",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=None,
        help="Maximum final matches to include in the report.",
    )
    parser.add_argument(
        "--include-shown",
        action="store_true",
        help="Include jobs that appeared in prior reports.",
    )
    parser.add_argument(
        "--no-mark-shown",
        action="store_true",
        help="Do not record report jobs as already shown.",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Do not expand to the backup freshness window if few jobs are found.",
    )
    parser.add_argument(
        "--embed-score",
        action="store_true",
        help="Use cached local embeddings to boost the top fast-scored candidates.",
    )
    parser.add_argument(
        "--strategy-file",
        type=Path,
        default=Path("../data/reports/theirstack_search_strategy.json"),
        help="Last planner-generated strategy used for roles and scoring keywords.",
    )
    return parser.parse_args()


async def main() -> None:
    args = parse_args()

    from app.database import AsyncSessionLocal
    from app.services.fresh_report_service import (
        build_fresh_report,
        find_repo_root,
        load_report_config,
        mark_jobs_shown,
        render_markdown_report,
        write_scored_jobs_csv,
    )

    repo_root = find_repo_root()
    config_path = args.config
    if config_path and not config_path.is_absolute():
        config_path = (Path.cwd() / config_path).resolve()

    config = load_report_config(config_path)
    if args.max_results is not None:
        config["max_results"] = max(1, args.max_results)

    strategy_path = args.strategy_file
    if not strategy_path.is_absolute():
        strategy_path = (Path.cwd() / strategy_path).resolve()
    from app.services.theirstack_query_planner import (
        apply_generated_strategy,
        load_saved_search_strategy,
    )

    saved_strategy = load_saved_search_strategy(strategy_path)
    if saved_strategy:
        config = apply_generated_strategy(config, saved_strategy)
    else:
        print(f"Warning: no generated strategy found at {strategy_path}; role/keyword scoring will be limited.")

    async with AsyncSessionLocal() as db:
        matches = await build_fresh_report(
            db,
            config,
            repo_root=repo_root,
            include_backup=not args.no_backup,
            exclude_previously_shown=not args.include_shown,
            use_embeddings=args.embed_score,
        )

    markdown = render_markdown_report(matches, config)
    if args.output:
        output_path = args.output
        if not output_path.is_absolute():
            output_path = (Path.cwd() / output_path).resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(markdown, encoding="utf-8")
        print(f"Wrote report: {output_path}")
    else:
        print(markdown)

    scored_csv_path = args.scored_csv_output
    if not scored_csv_path.is_absolute():
        scored_csv_path = (Path.cwd() / scored_csv_path).resolve()
    write_scored_jobs_csv(scored_csv_path, matches)
    print(f"Wrote scored CSV: {scored_csv_path}")

    if matches and not args.no_mark_shown:
        mark_jobs_shown(repo_root, matches)


if __name__ == "__main__":
    asyncio.run(main())

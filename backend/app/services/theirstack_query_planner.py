from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.services.fresh_report_service import deep_merge, load_material_profile
from app.services.theirstack_jobs import build_theirstack_query, drop_empty_values


LLM_QUERY_FIELDS = {
    "job_title_or",
    "job_country_code_or",
    "job_location_pattern_or",
    "job_description_contains_or",
    "job_technology_slug_or",
    "remote",
}


@dataclass
class PlannedTheirStackQuery:
    name: str
    rationale: str
    payload: dict[str, Any]

    @property
    def limit(self) -> int:
        return int(self.payload.get("limit") or 0)


@dataclass
class GeneratedSearchStrategy:
    profile_summary: str
    primary_roles: list[str]
    secondary_roles: list[str]
    reach_roles: list[str]
    positive_keywords: list[str]
    technology_slugs: list[str]
    evidence: list[str]
    user_added_roles: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "profile_summary": self.profile_summary,
            "roles": {
                "primary": self.primary_roles,
                "secondary": self.secondary_roles,
                "reach": self.reach_roles,
            },
            "keywords": {"positive": self.positive_keywords},
            "technology_slugs": self.technology_slugs,
            "evidence": self.evidence,
            "user_added_roles": self.user_added_roles,
        }


@dataclass
class PlannedSearchRun:
    strategy: GeneratedSearchStrategy
    queries: list[PlannedTheirStackQuery]
    runtime_config: dict[str, Any]


def _unique_strings(values: Any, maximum: int = 20) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        key = text.lower()
        if not text or key in seen:
            continue
        seen.add(key)
        result.append(text)
        if len(result) >= maximum:
            break
    return result


def _merge_unique(*groups: Any, maximum: int = 50) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for value in _unique_strings(group, maximum=maximum):
            key = value.lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(value)
            if len(result) >= maximum:
                return result
    return result


def _normalized(value: str) -> str:
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in value).split())


def _matches_any_phrase(value: str, phrases: list[str]) -> bool:
    normalized_value = _normalized(value)
    return any(_normalized(phrase) in normalized_value for phrase in phrases if _normalized(phrase))


def _planner_int(planner_config: dict[str, Any], key: str, default: int) -> int:
    try:
        return max(1, int(planner_config.get(key) or default))
    except (TypeError, ValueError):
        return default


def _dynamic_query_cap(
    raw_plan: dict[str, Any],
    config: dict[str, Any],
    budget: int,
) -> int:
    provider_config = config.get("theirstack", {})
    planner_config = (config.get("planner") or {}) | (provider_config.get("planner") or {})
    hard_cap = _planner_int(planner_config, "max_query_cap", 6)
    min_jobs_per_query = _planner_int(planner_config, "min_jobs_per_query", 6)
    budget_cap = max(1, budget // min_jobs_per_query)

    strategy = raw_plan.get("strategy") if isinstance(raw_plan, dict) else {}
    roles = strategy.get("roles") if isinstance(strategy, dict) and isinstance(strategy.get("roles"), dict) else {}
    primary = _unique_strings(roles.get("primary"), maximum=16)
    secondary = _unique_strings(roles.get("secondary"), maximum=10)
    reach = _unique_strings(roles.get("reach"), maximum=8)
    manual = _unique_strings(
        config.get("search_overrides", {}).get("additional_roles"),
        maximum=12,
    )

    role_bucket_count = sum(1 for group in (primary, secondary, reach, manual) if group)
    role_name_count = len(_merge_unique(primary, secondary, reach, manual, maximum=50))
    role_count_cap = max(1, (role_name_count + 2) // 3)
    desired = max(1, role_bucket_count, role_count_cap)
    if desired == 1:
        candidates = raw_plan.get("queries") if isinstance(raw_plan, dict) else None
        if isinstance(candidates, list) and candidates:
            desired = len(candidates)
    return min(hard_cap, budget_cap, desired)


def sanitize_generated_strategy(
    raw_plan: dict[str, Any],
    user_added_roles: list[str] | None = None,
) -> GeneratedSearchStrategy:
    strategy = raw_plan.get("strategy") if isinstance(raw_plan, dict) else {}
    if not isinstance(strategy, dict):
        strategy = {}
    roles = strategy.get("roles") if isinstance(strategy.get("roles"), dict) else {}
    keywords = strategy.get("keywords") if isinstance(strategy.get("keywords"), dict) else {}
    manual_roles = _unique_strings(user_added_roles or [], maximum=12)
    primary = _merge_unique(manual_roles, roles.get("primary"), maximum=16)
    positive_keywords = _unique_strings(keywords.get("positive"), maximum=30)
    technology_slugs = _unique_strings(strategy.get("technology_slugs"), maximum=20)

    if not primary:
        primary = ["software engineer", "software developer"]
    if not positive_keywords:
        positive_keywords = technology_slugs or ["software engineering", "api", "backend"]

    return GeneratedSearchStrategy(
        profile_summary=str(strategy.get("profile_summary") or "")[:1000],
        primary_roles=primary,
        secondary_roles=_unique_strings(roles.get("secondary"), maximum=10),
        reach_roles=_unique_strings(roles.get("reach"), maximum=8),
        positive_keywords=positive_keywords,
        technology_slugs=technology_slugs,
        evidence=_unique_strings(strategy.get("evidence"), maximum=12),
        user_added_roles=manual_roles,
    )


def apply_generated_strategy(
    config: dict[str, Any],
    strategy: GeneratedSearchStrategy,
) -> dict[str, Any]:
    exclusions = config.get("exclusions", {})
    return deep_merge(
        config,
        {
            "roles": {
                "primary": strategy.primary_roles,
                "secondary": strategy.secondary_roles,
                "reach": strategy.reach_roles,
            },
            "keywords": {
                "positive": strategy.positive_keywords,
                "negative": _unique_strings(exclusions.get("phrases"), maximum=30),
            },
            "theirstack": {
                "roles": [
                    *strategy.primary_roles,
                    *strategy.secondary_roles,
                    *strategy.reach_roles,
                ],
                "technology_keywords": strategy.positive_keywords,
                "technology_slugs": strategy.technology_slugs,
            },
        },
    )


def load_saved_search_strategy(path: Path) -> GeneratedSearchStrategy | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    strategy = payload.get("generated_strategy", payload)
    if not isinstance(strategy, dict):
        return None
    return sanitize_generated_strategy(
        {"strategy": strategy},
        user_added_roles=_unique_strings(strategy.get("user_added_roles"), maximum=12),
    )


def sanitize_llm_query_plan(
    raw_plan: dict[str, Any],
    config: dict[str, Any],
    run_credit_budget: int | None = None,
) -> list[PlannedTheirStackQuery]:
    provider_config = config.get("theirstack", {})
    budget = max(1, int(run_credit_budget or provider_config.get("run_credit_budget") or 30))
    max_queries = _dynamic_query_cap(raw_plan, config, budget)
    base = build_theirstack_query(config, limit=budget).payload
    user_added_roles = _unique_strings(
        config.get("search_overrides", {}).get("additional_roles"),
        maximum=12,
    )
    senior_allowlist = _unique_strings(provider_config.get("senior_title_allowlist"), maximum=12)
    senior_exception_roles = [
        role for role in user_added_roles if _matches_any_phrase(role, senior_allowlist)
    ]
    normal_user_added_roles = [
        role for role in user_added_roles if role not in senior_exception_roles
    ]
    candidates = raw_plan.get("queries") if isinstance(raw_plan, dict) else None
    if not isinstance(candidates, list):
        candidates = []

    reserve_senior_exception_query = bool(senior_exception_roles)
    candidate_cap = max_queries - 1 if reserve_senior_exception_query and max_queries > 1 else max_queries
    usable_candidates = [
        candidate
        for candidate in candidates[:candidate_cap]
        if isinstance(candidate, dict)
        and isinstance(candidate.get("query", candidate), dict)
    ][:budget]
    planned: list[PlannedTheirStackQuery] = []
    remaining = budget
    remaining_queries = len(usable_candidates) + (1 if reserve_senior_exception_query else 0)
    for index, candidate in enumerate(usable_candidates, start=1):
        proposed = candidate.get("query", candidate)
        query_limit = max(1, remaining // remaining_queries)
        payload: dict[str, Any] = {}
        for field in LLM_QUERY_FIELDS:
            value = proposed.get(field)
            if field == "remote":
                if isinstance(value, bool):
                    payload[field] = value
            else:
                cleaned = _unique_strings(value)
                if cleaned:
                    payload[field] = cleaned

        allowed_countries = {value.upper() for value in base.get("job_country_code_or", [])}
        proposed_countries = [
            value.upper()
            for value in payload.get("job_country_code_or", [])
            if value.upper() in allowed_countries
        ]
        payload["job_country_code_or"] = proposed_countries or base.get("job_country_code_or", [])
        payload["job_title_or"] = payload.get("job_title_or") or base.get("job_title_or", [])
        if senior_exception_roles:
            payload["job_title_or"] = [
                role
                for role in payload["job_title_or"]
                if not _matches_any_phrase(role, senior_allowlist)
            ] or normal_user_added_roles or ["software engineer", "software developer"]
        if index == 1 and normal_user_added_roles:
            payload["job_title_or"] = _merge_unique(
                normal_user_added_roles,
                payload["job_title_or"],
                maximum=24,
            )
        payload["limit"] = query_limit
        payload["posted_at_max_age_days"] = int(base.get("posted_at_max_age_days") or 7)
        payload["job_title_not"] = _merge_unique(base.get("job_title_not", []))
        payload["job_description_pattern_not"] = _merge_unique(base.get("job_description_pattern_not", []))
        payload["url_domain_not"] = _merge_unique(base.get("url_domain_not", []))
        payload["property_exists_and"] = _merge_unique(base.get("property_exists_and", []), ["final_url"])
        payload["include_total_results"] = False
        payload["order_by"] = [{"desc": True, "field": "date_posted"}]
        if "remote" in base:
            payload["remote"] = base["remote"]

        planned.append(
            PlannedTheirStackQuery(
                name=str(candidate.get("name") or f"query-{index}")[:80],
                rationale=str(candidate.get("rationale") or "")[:500],
                payload=drop_empty_values(payload),
            )
        )
        remaining -= query_limit
        remaining_queries -= 1

    if reserve_senior_exception_query and remaining > 0:
        allowed_title_not = [
            term
            for term in _merge_unique(base.get("job_title_not", []))
            if _normalized(term) not in {"sr", "senior"}
        ]
        positive_data_terms = [
            term
            for term in _merge_unique(
                provider_config.get("technology_keywords"),
                config.get("keywords", {}).get("positive"),
                ["sql", "python", "data analysis", "excel"],
                maximum=12,
            )
            if any(marker in _normalized(term) for marker in ["sql", "python", "data", "excel", "analytics"])
        ][:8]
        payload = {
            "job_title_or": _merge_unique(senior_exception_roles, ["data analyst"], maximum=8),
            "job_country_code_or": base.get("job_country_code_or", []),
            "job_description_contains_or": positive_data_terms or ["sql", "python", "data analysis"],
            "limit": max(1, remaining),
            "posted_at_max_age_days": int(base.get("posted_at_max_age_days") or 7),
            "job_title_not": allowed_title_not,
            "job_description_pattern_not": _merge_unique(base.get("job_description_pattern_not", [])),
            "url_domain_not": _merge_unique(base.get("url_domain_not", [])),
            "property_exists_and": _merge_unique(base.get("property_exists_and", []), ["final_url"]),
            "include_total_results": False,
            "order_by": [{"desc": True, "field": "date_posted"}],
        }
        if "remote" in base:
            payload["remote"] = base["remote"]
        planned.append(
            PlannedTheirStackQuery(
                name="Senior Data Analyst Exception",
                rationale="User explicitly wants senior data analyst roles included while other senior titles remain blocked.",
                payload=drop_empty_values(payload),
            )
        )

    if planned:
        return planned

    fallback = build_theirstack_query(config, limit=budget)
    return [
        PlannedTheirStackQuery(
            name="generated-strategy-fallback",
            rationale="Planner returned no usable query portfolio; using its generated strategy as one bounded query.",
            payload=fallback.payload,
        )
    ]


def _parse_json_response(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if "```" in text:
        text = text.split("```", 1)[1]
        if text.startswith("json"):
            text = text[4:]
        text = text.split("```", 1)[0]
    payload = json.loads(text.strip())
    if not isinstance(payload, dict):
        raise ValueError("Search plan must be a JSON object.")
    return payload


async def _deepseek_json_chat(
    prompt: str,
    *,
    model: str,
    api_key: str,
    api_base: str,
) -> dict[str, Any]:
    resolved_api_base = api_base or "https://api.deepseek.com"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.post(
            f"{resolved_api_base.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"DeepSeek HTTP {response.status_code} for /chat/completions: {response.text[:1000]}"
        ) from exc
    data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"DeepSeek response did not contain chat message content: {data}") from exc
    if not isinstance(content, str):
        raise RuntimeError(f"DeepSeek chat message content was not text: {data}")
    return _parse_json_response(content)


async def plan_theirstack_search(
    config: dict[str, Any],
    repo_root: Path,
    run_credit_budget: int | None = None,
) -> PlannedSearchRun:
    settings = get_settings()
    if not settings.deepseek_api_key:
        raise ValueError("DEEPSEEK_API_KEY must be set for DeepSeek search-strategy generation.")

    provider_config = config.get("theirstack", {})
    planner_config = (config.get("planner") or {}) | (provider_config.get("planner") or {})
    profile = load_material_profile(config, repo_root)
    if not profile.text.strip():
        raise ValueError(
            "No readable candidate materials were found. Add resume, transcript, or project-note paths under [materials]."
        )

    budget = max(1, int(run_credit_budget or provider_config.get("run_credit_budget") or 30))
    prompt_query_cap = min(
        _planner_int(planner_config, "max_query_cap", 6),
        max(1, budget // _planner_int(planner_config, "min_jobs_per_query", 6)),
    )
    model_name = str(
        planner_config.get("model")
        or config.get("deepseek", {}).get("model")
        or "deepseek-v4-flash"
    )
    hard_constraints = {
        "experience": config.get("experience", {}),
        "locations": config.get("locations", {}),
        "exclusions": config.get("exclusions", {}),
        "user_requested_additional_roles": config.get("search_overrides", {}).get(
            "additional_roles",
            [],
        ),
        "theirstack": {
            key: value
            for key, value in provider_config.items()
            if key not in {"roles", "technology_keywords", "technology_slugs", "planner"}
        },
    }
    prompt = f"""
Create a reusable job-search strategy and a small portfolio of TheirStack queries
for this candidate.

Derive role families, adjacent opportunities, technologies, and search vocabulary
from the candidate materials themselves. The human configuration contains only
hard constraints; it intentionally does not provide preferred roles or positive
keywords for you to copy.

Rules:
- Return only valid JSON.
- Do not rank jobs and do not invent candidate experience.
- Every generated role or skill must be supported by the candidate materials.
- Preserve user-requested additional roles in the search portfolio even when
  they are adjacent to the document-derived strategy.
- Include broad industry-standard title variants employers actually use, not
  only exact titles appearing in the documents.
- Distinguish strong-fit primary roles, credible adjacent roles, and ambitious
  reach roles.
- Positive keywords should include demonstrated technologies, transferable
  engineering concepts, and useful synonyms for search and scoring.
- Prefer complementary queries over repeating the same title list.
- Keep queries broad enough to return results, but early-career relevant.
- The code enforces freshness, senior-title exclusions, allowed countries,
  original application URLs, duplicate exclusions, and credit limits.
- You may use only these query fields: {sorted(LLM_QUERY_FIELDS)}.
- Choose the number of queries from the role families you derive. Return as
  many complementary queries as the candidate strategy justifies, up to
  {prompt_query_cap}.
- Do not choose per-query limits. Code divides the {budget}-job run budget.

JSON shape:
{{
  "strategy": {{
    "profile_summary": "concise evidence-based candidate summary",
    "roles": {{
      "primary": ["..."],
      "secondary": ["..."],
      "reach": ["..."]
    }},
    "keywords": {{"positive": ["..."]}},
    "technology_slugs": ["python", "react"],
    "evidence": ["short document-grounded reason"]
  }},
  "queries": [
    {{
      "name": "short label",
      "rationale": "one sentence",
      "query": {{
        "job_title_or": ["..."],
        "job_country_code_or": ["CA"],
        "job_location_pattern_or": ["Toronto"],
        "job_description_contains_or": ["python"],
        "job_technology_slug_or": ["python"],
        "remote": false
      }}
    }}
  ]
}}

Human hard constraints:
{json.dumps(hard_constraints, ensure_ascii=True)}

Candidate materials:
{profile.text[:18000]}
""".strip()

    raw_plan = await _deepseek_json_chat(
        prompt,
        model=model_name,
        api_key=settings.deepseek_api_key,
        api_base=settings.deepseek_api_base,
    )
    strategy = sanitize_generated_strategy(
        raw_plan,
        user_added_roles=_unique_strings(
            config.get("search_overrides", {}).get("additional_roles"),
            maximum=12,
        ),
    )
    runtime_config = apply_generated_strategy(config, strategy)
    queries = sanitize_llm_query_plan(raw_plan, runtime_config, run_credit_budget=budget)
    return PlannedSearchRun(strategy=strategy, queries=queries, runtime_config=runtime_config)

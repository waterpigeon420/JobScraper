from __future__ import annotations

from app.services.theirstack_query_planner import (
    apply_generated_strategy,
    sanitize_llm_query_plan,
    sanitize_generated_strategy,
)


def test_sanitize_plan_enforces_budget_and_hard_filters() -> None:
    config = {
        "theirstack": {
            "run_credit_budget": 12,
            "posted_at_max_age_days": 7,
            "roles": ["software engineer"],
            "country_codes": ["CA", "US"],
            "blocked_title_terms": ["senior", "staff"],
            "blocked_domains": ["bebee.com"],
            "property_exists_and": ["final_url"],
            "job_description_pattern_not": [r"\b(?:7|8|10)\+?\s*(?:years|yrs)\b"],
        }
    }
    raw = {
        "queries": [
            {
                "name": "backend",
                "query": {
                    "job_title_or": ["backend engineer"],
                    "job_country_code_or": ["CA", "GB"],
                    "job_technology_slug_or": ["python"],
                    "posted_at_max_age_days": 90,
                    "job_title_not": [],
                },
            },
            {
                "name": "full stack",
                "query": {
                    "job_title_or": ["full stack developer"],
                    "job_country_code_or": ["US"],
                },
            },
        ]
    }

    planned = sanitize_llm_query_plan(raw, config)

    assert [query.limit for query in planned] == [6, 6]
    assert sum(query.limit for query in planned) == 12
    assert planned[0].payload["posted_at_max_age_days"] == 7
    assert planned[0].payload["job_title_not"] == ["senior", "staff"]
    assert planned[0].payload["job_description_pattern_not"] == [r"\b(?:7|8|10)\+?\s*(?:years|yrs)\b"]
    assert planned[0].payload["url_domain_not"] == ["bebee.com"]
    assert planned[0].payload["property_exists_and"] == ["final_url"]
    assert planned[0].payload["job_country_code_or"] == ["CA"]
    assert "job_technology_slug_or" not in planned[0].payload


def test_sanitize_plan_falls_back_to_configured_query() -> None:
    config = {
        "roles": {"primary": ["junior software engineer"]},
        "theirstack": {
            "run_credit_budget": 5,
            "posted_at_max_age_days": 3,
            "country_codes": ["CA"],
        },
    }

    planned = sanitize_llm_query_plan({"queries": []}, config)

    assert len(planned) == 1
    assert planned[0].name == "generated-strategy-fallback"
    assert planned[0].limit == 5
    assert planned[0].payload["job_title_or"] == ["junior software engineer"]


def test_sanitize_plan_drops_unsupported_fields() -> None:
    config = {
        "theirstack": {
            "run_credit_budget": 5,
            "roles": ["software engineer"],
            "country_codes": ["CA"],
        }
    }
    raw = {
        "queries": [
            {
                "query": {
                    "job_title_or": ["new grad software engineer"],
                    "job_description_contains_and": ["python"],
                    "job_description_contains_or": ["fastapi"],
                    "job_technology_slug_or": ["python"],
                    "remote": False,
                }
            }
        ]
    }

    planned = sanitize_llm_query_plan(raw, config)

    assert "job_description_contains_and" not in planned[0].payload
    assert planned[0].payload["job_description_contains_or"] == ["fastapi"]
    assert "job_technology_slug_or" not in planned[0].payload
    assert "remote" not in planned[0].payload


def test_remote_policy_comes_only_from_config() -> None:
    config = {
        "theirstack": {
            "run_credit_budget": 5,
            "roles": ["software engineer"],
            "country_codes": ["CA"],
            "remote": True,
        }
    }
    raw = {
        "queries": [
            {"name": "backend", "query": {"job_title_or": ["backend engineer"], "remote": False}}
        ]
    }

    planned = sanitize_llm_query_plan(raw, config)

    assert planned[0].payload["remote"] is True


def test_query_count_never_exceeds_small_credit_budget() -> None:
    config = {
        "theirstack": {
            "run_credit_budget": 2,
            "roles": ["software engineer"],
            "country_codes": ["CA"],
        }
    }
    raw = {
        "queries": [
            {"name": "one", "query": {"job_title_or": ["backend engineer"]}},
            {"name": "two", "query": {"job_title_or": ["ml engineer"]}},
            {"name": "three", "query": {"job_title_or": ["frontend engineer"]}},
        ]
    }

    planned = sanitize_llm_query_plan(raw, config)

    assert len(planned) == 1
    assert sum(query.limit for query in planned) == 2


def test_dynamic_query_count_follows_generated_role_families() -> None:
    config = {
        "search_overrides": {"additional_roles": ["developer tools engineer"]},
        "theirstack": {
            "run_credit_budget": 30,
            "roles": ["software engineer"],
            "country_codes": ["CA", "US"],
        },
    }
    raw = {
        "strategy": {
            "roles": {
                "primary": ["backend engineer", "full stack engineer"],
                "secondary": ["platform engineer"],
                "reach": ["machine learning engineer"],
            },
            "keywords": {"positive": ["python"]},
        },
        "queries": [
            {"name": "backend", "query": {"job_title_or": ["backend engineer"]}},
            {"name": "full stack", "query": {"job_title_or": ["full stack engineer"]}},
            {"name": "platform", "query": {"job_title_or": ["platform engineer"]}},
            {"name": "ml", "query": {"job_title_or": ["machine learning engineer"]}},
        ],
    }
    strategy = sanitize_generated_strategy(
        raw,
        user_added_roles=config["search_overrides"]["additional_roles"],
    )
    runtime_config = apply_generated_strategy(config, strategy)

    planned = sanitize_llm_query_plan(raw, runtime_config)

    assert len(planned) == 4
    assert [query.limit for query in planned] == [7, 7, 8, 8]


def test_generated_strategy_populates_runtime_roles_and_keywords() -> None:
    raw = {
        "strategy": {
            "profile_summary": "Backend-focused new graduate.",
            "roles": {
                "primary": ["backend engineer"],
                "secondary": ["platform engineer"],
                "reach": ["infrastructure engineer"],
            },
            "keywords": {"positive": ["python", "distributed systems"]},
            "technology_slugs": ["python"],
            "evidence": ["Built production APIs."],
        }
    }
    strategy = sanitize_generated_strategy(raw)
    config = apply_generated_strategy(
        {
            "exclusions": {"phrases": ["commission only"]},
            "theirstack": {"country_codes": ["CA"]},
        },
        strategy,
    )

    assert config["roles"]["primary"] == ["backend engineer"]
    assert config["keywords"]["positive"] == ["python", "distributed systems"]
    assert config["keywords"]["negative"] == ["commission only"]
    assert "technology_slugs" not in config["theirstack"]


def test_user_roles_are_added_to_strategy_and_first_query() -> None:
    config = {
        "search_overrides": {"additional_roles": ["developer tools engineer"]},
        "theirstack": {
            "run_credit_budget": 5,
            "country_codes": ["CA"],
        },
    }
    raw = {
        "strategy": {
            "roles": {"primary": ["backend engineer"]},
            "keywords": {"positive": ["python"]},
        },
        "queries": [
            {"name": "backend", "query": {"job_title_or": ["backend engineer"]}},
        ],
    }
    strategy = sanitize_generated_strategy(
        raw,
        user_added_roles=config["search_overrides"]["additional_roles"],
    )
    runtime_config = apply_generated_strategy(config, strategy)
    planned = sanitize_llm_query_plan(raw, runtime_config)

    assert strategy.primary_roles[0] == "developer tools engineer"
    assert strategy.user_added_roles == ["developer tools engineer"]
    assert planned[0].payload["job_title_or"][0] == "developer tools engineer"

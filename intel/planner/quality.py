"""Benchmarks offline para decomposição e contrato de pesquisa."""

from __future__ import annotations

from intel.planner.discovery import PROVIDER_BUDGETS, benchmark_cases
from intel.planner.research import (
    DIMENSIONS, RESEARCH_PLAN_SCHEMA, RESEARCH_PLAN_VERSION,
    research_benchmark_cases, validate_market_research_plan,
)

BENCHMARK_VERSION = "2.0"


def run_benchmark() -> dict:
    """Executa golden cases locais; não consulta APIs nem mede mercado real."""
    from intel.planner.core import DEFAULT_SOURCES, build_plan

    results = []
    legacy_cases = benchmark_cases()
    for case in legacy_cases:
        plan = build_plan(case["brief"], sources=case["sources"])
        expected_clusters = set(case["expected_clusters"])
        decomposition = plan["decomposition"]
        actual_clusters = set(decomposition["problem_clusters"])
        providers = case["sources"]
        clusters_by_provider = plan["quality_review"]["clusters_by_provider"]
        source_coverage = all(
            expected_clusters.issubset(set(clusters_by_provider.get(provider, [])))
            for provider in providers
        )
        profile_match = decomposition["profile_id"] == case["expected_profile"]
        cluster_match = actual_clusters == expected_clusters
        no_duplicates = plan["quality_review"]["duplicate_query_count"] == 0
        no_audience_only = not plan["quality_review"]["audience_only_query_ids"]
        budgets_ok = all(
            plan["quality_review"]["counts_by_provider"].get(provider, 0)
            <= PROVIDER_BUDGETS.get(provider, 100)
            for provider in providers
        )
        quality_state_match = plan["quality_review"]["status"] == case["expected_quality_status"]
        source_language_alignment = plan["quality_review"]["source_language_alignment"]
        metadata_complete = plan["quality_review"]["traceability_metadata_complete"]
        query_limits_ok = plan["quality_review"]["query_provider_limits_ok"]
        contract = plan.get("market_research_plan")
        try:
            validate_market_research_plan(contract)
            contract_valid = True
        except (TypeError, ValueError):
            contract_valid = False
        passed = all((profile_match, cluster_match, source_coverage, no_duplicates,
                      no_audience_only, budgets_ok, quality_state_match,
                      source_language_alignment, metadata_complete, query_limits_ok,
                      contract_valid))
        precision = len(expected_clusters & actual_clusters) / len(actual_clusters) if actual_clusters else 0.0
        recall = len(expected_clusters & actual_clusters) / len(expected_clusters) if expected_clusters else 0.0
        results.append({
            "id": case["id"],
            "category": "curated_decomposition_regression",
            "passed": passed,
            "profile_match": profile_match,
            "cluster_match": cluster_match,
            "expected_clusters": sorted(expected_clusters),
            "actual_clusters": sorted(actual_clusters),
            "cluster_precision": round(precision, 3),
            "cluster_recall": round(recall, 3),
            "source_coverage": source_coverage,
            "no_duplicate_queries": no_duplicates,
            "no_audience_only_queries": no_audience_only,
            "within_provider_budgets": budgets_ok,
            "quality_state_match": quality_state_match,
            "source_language_alignment": source_language_alignment,
            "traceability_metadata_complete": metadata_complete,
            "query_provider_limits_ok": query_limits_ok,
            "research_contract_valid": contract_valid,
            "actual_quality_status": plan["quality_review"]["status"],
            "expected_quality_status": case["expected_quality_status"],
            "query_count": plan["query_count"],
            "counts_by_provider": plan["quality_review"]["counts_by_provider"],
        })

    for case in research_benchmark_cases():
        plan = build_plan(case["brief"], sources=DEFAULT_SOURCES)
        contract = plan.get("market_research_plan")
        try:
            validate_market_research_plan(contract)
            contract_valid = True
        except (TypeError, ValueError):
            contract_valid = False
        dimensions = contract.get("research_dimensions", []) if isinstance(contract, dict) else []
        dimension_ids = [item.get("id") for item in dimensions if isinstance(item, dict)]
        expected_dimension_ids = [item["id"] for item in DIMENSIONS]
        query_dimensions_valid = all(
            item.get("dimension_id") in set(expected_dimension_ids)
            for item in plan["queries"]
        )
        hypotheses_are_unverified = all(
            item.get("evidence_status") == "unverified_hypothesis"
            and item.get("not_a_finding") is True
            for item in contract.get("problem_hypotheses", [])
        ) if isinstance(contract, dict) else False
        no_inferred_geography = (
            contract.get("input", {}).get("geography") is None
            and "not_provided" in contract.get("input", {}).get("geography_status", "")
        ) if isinstance(contract, dict) else False
        no_fabricated_segments = (
            contract.get("market_discovery", {}).get("actual_segments") == []
        ) if isinstance(contract, dict) else False
        language_match = (
            contract.get("input", {}).get("language") == case["language"]
        ) if isinstance(contract, dict) else False
        unique_ids = len({item["query_id"] for item in plan["queries"]}) == plan["query_count"]
        budget_ok = all(
            plan["quality_review"]["counts_by_provider"].get(provider, 0)
            <= PROVIDER_BUDGETS.get(provider, 100)
            for provider in DEFAULT_SOURCES
        )
        passed = all((contract_valid, dimension_ids == expected_dimension_ids,
                      query_dimensions_valid, hypotheses_are_unverified,
                      no_inferred_geography, no_fabricated_segments, language_match,
                      unique_ids, budget_ok))
        results.append({
            "id": case["id"],
            "category": "generic_topic_research_contract",
            "passed": passed,
            "research_contract_valid": contract_valid,
            "all_dimensions_present_in_canonical_order": dimension_ids == expected_dimension_ids,
            "query_dimensions_valid": query_dimensions_valid,
            "hypotheses_marked_unverified": hypotheses_are_unverified,
            "geography_not_inferred": no_inferred_geography,
            "segments_not_fabricated": no_fabricated_segments,
            "input_language_preserved": language_match,
            "query_ids_unique": unique_ids,
            "within_provider_budgets": budget_ok,
            "query_count": plan["query_count"],
            "profile_id": plan["decomposition"]["profile_id"],
        })

    passed_count = sum(1 for item in results if item["passed"])
    curated_count = len(legacy_cases)
    generic_count = len(results) - curated_count
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "research_contract": {"schema": RESEARCH_PLAN_SCHEMA, "version": RESEARCH_PLAN_VERSION},
        "method": "offline deterministic golden cases",
        "interpretation": (
            "Mede regressões do decompositor curado e integridade do contrato genérico; "
            "não mede relevância real dos resultados, cobertura comercial, demanda de mercado, "
            "prevalência do problema ou disposição a pagar."
        ),
        "summary": {
            "passed": passed_count,
            "failed": len(results) - passed_count,
            "total": len(results),
            "curated_decomposition_cases": curated_count,
            "generic_research_contract_cases": generic_count,
        },
        "status": "passed" if passed_count == len(results) else "failed",
        "cases": results,
    }

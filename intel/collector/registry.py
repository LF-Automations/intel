"""Registro leve de adaptadores de coleta.

Uma nova fonte deve adicionar um adaptador explícito (provider + task_type),
validar governança/cotas no cliente e implementar seu coletor. A presença no
catálogo de provedores, sozinha, não habilita chamadas externas.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CollectorAdapter:
    provider: str
    task_type: str
    research_role: str
    geographic_scope: str
    representative_of_brazilian_smbs: bool = False


ADAPTERS = {
    "hn_algolia": CollectorAdapter(
        provider="hn_algolia",
        task_type="hn_search",
        research_role="qualitative_discussion_discovery",
        geographic_scope="international",
        representative_of_brazilian_smbs=False,
    ),
    "github_issues": CollectorAdapter(
        provider="github_issues",
        task_type="github_issue_search",
        research_role="public_software_issue_discovery",
        geographic_scope="international_technical_communities",
        representative_of_brazilian_smbs=False,
    ),
    "stackexchange": CollectorAdapter(
        provider="stackexchange",
        task_type="stackexchange_search",
        research_role="technical_question_and_friction_discovery",
        geographic_scope="international_technical_communities",
        representative_of_brazilian_smbs=False,
    ),
}


def validate_source_options(provider: str, options) -> dict:
    """Valida opções específicas de cada adaptador antes de persistir a tarefa."""
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ValueError("source_options precisa ser um objeto JSON.")
    if provider == "hn_algolia":
        allowed = set()
        if options:
            raise ValueError("Hacker News não aceita source_options nesta versão.")
        return {}
    if provider == "github_issues":
        from intel.github_search import SORTS
        allowed = {"sort"}
        if set(options) - allowed:
            raise ValueError("Opção desconhecida para GitHub Issues.")
        sort = options.get("sort", "best")
        if not isinstance(sort, str) or sort not in SORTS:
            raise ValueError("Ordenação inválida para GitHub Issues.")
        return {"sort": sort}
    if provider == "stackexchange":
        from intel.stackexchange_search import SITES, SORTS
        allowed = {"site", "sort"}
        if set(options) - allowed:
            raise ValueError("Opção desconhecida para Stack Exchange.")
        site = options.get("site", "stackoverflow")
        sort = options.get("sort", "relevance")
        if (not isinstance(site, str) or not isinstance(sort, str)
                or site not in SITES or sort not in SORTS):
            raise ValueError("Site ou ordenação inválidos para Stack Exchange.")
        return {"site": site, "sort": sort}
    raise ValueError(f"Provedor sem validação de opções: {provider}.")


def adapter_for_provider(provider: str) -> CollectorAdapter | None:
    """Retorna somente adaptadores implementados; catálogo não implica suporte."""
    return ADAPTERS.get(provider)


def build_handlers(conn, investigation_id: int, *, overrides: dict | None = None) -> dict:
    """Constrói handlers carregando os coletores concretos de forma tardia."""
    from intel.collector.hn import collect_task as collect_hn
    from intel.collector.github import collect_task as collect_github
    from intel.collector.stackexchange import collect_task as collect_stackexchange

    overrides = overrides or {}
    collectors = {
        "hn_search": overrides.get("hn_search", collect_hn),
        "github_issue_search": overrides.get("github_issue_search", collect_github),
        "stackexchange_search": overrides.get("stackexchange_search", collect_stackexchange),
    }
    return {
        task_type: (lambda task, collector=collector: collector(
            conn, task, investigation_id=investigation_id
        ))
        for task_type, collector in collectors.items()
    }

"""Planejamento determinístico de pesquisas multi-fonte, sem chamadas externas.

Além das tarefas executáveis nas fontes atuais, cada plano inclui um contrato
estruturado para pesquisa de oportunidades tecnológicas. O contrato explicita
as dimensões ainda sem cobertura; não substitui enriquecimento semântico ou
fontes comerciais.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass

from intel import github_search, hn_search, stackexchange_search
from intel.investigations import InvestigationError, validar_periodo
from intel.planner import discovery, research

PLAN_VERSION = "5.0"
DEFAULT_SOURCES = ("hn_algolia", "github_issues", "stackexchange")
SUPPORTED_SOURCES = frozenset(DEFAULT_SOURCES)
BRIEF_MAX = 1_000
DEFAULT_RESULTS_PER_QUERY = 20
PLANNER_QUERY_MAX = 80


class PlannerError(Exception):
    """Erro de entrada ou de construção do plano; seguro para exibir na CLI."""


@dataclass(frozen=True)
class Facet:
    id: str
    name: str
    question: str
    purpose: str
    query_terms: str
    tags: str = "both"
    language: str = "en"
    pt_query_terms: str | None = None


# Termos curtos e focados. Cada consulta é independente: não misturamos
# sinônimos PT/EN na mesma frase porque o HN Algolia trata os termos como
# uma expressão de busca, não como alternativas OR.
FACETS = (
    Facet("problem_pain", "Problemas e dores",
          "Quais dificuldades ou frustrações são relatadas nesse contexto?",
          "Encontrar relatos diretos de problemas, dificuldades e pontos de atrito.",
          "problems", "both", "en", "problemas"),
    Facet("affected_audience", "Público afetado",
          "Quais usuários, clientes ou tipos de organização aparecem associados ao tema?",
          "Encontrar discussões que revelem quem vivencia ou utiliza as soluções.",
          "owners", "both", "en", "donos"),
    Facet("frequency_severity", "Frequência e gravidade",
          "Há sinais de recorrência, tempo perdido, custo ou impacto operacional?",
          "Procurar indicadores narrativos de repetição, esforço, custo e gravidade; relatos isolados não medem prevalência.",
          "manual work", "both", "en", "trabalho manual"),
    Facet("current_alternatives", "Alternativas atuais e improvisos",
          "Como as pessoas resolvem o problema atualmente?",
          "Encontrar ferramentas existentes, planilhas, processos manuais e improvisos.",
          "spreadsheets", "both", "en", "planilhas"),
    Facet("competitors", "Concorrentes e soluções",
          "Quais produtos, ferramentas ou empresas aparecem nesse espaço?",
          "Descobrir produtos e soluções mencionados; a identificação de empresas exigirá validação posterior.",
          "business software", "story", "en", "software empresarial"),
    Facet("pricing", "Preços e monetização",
          "Existem discussões sobre preço, cobrança, assinatura ou custo das soluções?",
          "Localizar referências a preços e modelos comerciais; a busca não comprova preço atual.",
          "software pricing", "both", "en", "preço software"),
    Facet("complaints", "Reclamações e insatisfação",
          "Quais reclamações ou experiências negativas são descritas?",
          "Priorizar comentários com críticas, frustrações, problemas e limitações percebidas.",
          "customer complaints", "comment", "en", "reclamações clientes"),
    Facet("unmet_needs", "Necessidades não atendidas",
          "Quais funcionalidades, melhorias ou necessidades são solicitadas?",
          "Encontrar pedidos de funcionalidades e sinais de necessidades não atendidas.",
          "feature requests", "comment", "en", "funcionalidades solicitadas"),
    Facet("barriers", "Barreiras de entrada e adoção",
          "Quais dificuldades de integração, migração, custo ou conformidade aparecem?",
          "Identificar obstáculos técnicos, operacionais, econômicos ou regulatórios mencionados.",
          "business integration", "both", "en", "integração empresarial"),
    Facet("counterevidence", "Contraevidências e soluções satisfatórias",
          "Que sinais indicam que o problema já foi resolvido ou que as soluções atuais funcionam bem?",
          "Procurar evidências que enfraqueçam hipóteses de oportunidade, incluindo experiências positivas.",
          "working solutions", "both", "en", "soluções funcionando"),
)

# Dicionário pequeno e explícito, não uma tradução automática. Uma expressão
# só recebe variante inglesa quando há mapeamento conhecido.
_TOPIC_ALIASES = (
    (("pequenas empresas", "pequeno negócio", "pequenos negócios", "small business", "small businesses"),
     "small business", "pequenas empresas"),
    (("prestador de serviços", "prestadores de serviços", "service provider", "service providers"),
     "service providers", "prestadores serviços"),
    (("cobrança", "cobranca", "faturamento", "billing", "invoicing"),
     "billing", "cobrança"),
    (("estoque", "inventário", "inventario", "inventory"), "inventory", "estoque"),
    (("pagamentos", "pagamento", "payments"), "payments", "pagamentos"),
    (("atendimento", "suporte ao cliente", "customer service", "customer support"),
     "customer service", "atendimento"),
    (("planilha", "planilhas", "spreadsheet", "spreadsheets"), "spreadsheets", "planilhas"),
    (("agendamento", "agenda", "scheduling", "appointments"), "scheduling", "agendamento"),
    (("contabilidade", "accounting", "bookkeeping"), "accounting", "contabilidade"),
    (("operações", "operacoes", "processos operacionais", "operations", "workflows"),
     "operations", "operações"),
    (("software", "sistema", "sistemas", "software", "tools"), "software", "software"),
)

_STOPWORDS = {
    "a", "as", "o", "os", "de", "da", "das", "do", "dos", "para", "por", "em",
    "no", "na", "nos", "nas", "com", "sem", "e", "ou", "um", "uma", "uns", "umas",
    "problema", "problemas", "operacional", "operacionais", "brasileira", "brasileiras",
    "brasileiro", "brasileiros", "mercado", "setor", "nicho", "desafios", "desafio",
    "análise", "analise", "pesquisa", "estudo", "de", "the", "for", "and", "or", "of",
}

_BROAD_ALTERNATIVES = {
    "small business": ("small companies", "pequeno negócio"),
    "service providers": ("service businesses", "profissionais autônomos"),
    "billing": ("invoicing", "faturamento"),
    "inventory": ("stock management", "controle estoque"),
    "payments": ("payment processing", "processamento pagamentos"),
    "customer service": ("customer support", "suporte clientes"),
    "spreadsheets": ("spreadsheets", "planilhas"),
    "scheduling": ("appointment management", "gestão agendamentos"),
    "accounting": ("bookkeeping", "escrituração contábil"),
}


def _broad_alternative(anchor_en: str, anchor_pt: str) -> tuple[str, str] | None:
    """Seleciona uma alternativa de expressão conhecida, sem traduzir por palpite."""
    pt_replacements = {
        "small business": ("pequenas empresas", "pequeno negócio"),
        "service providers": ("prestadores serviços", "profissionais autônomos"),
        "billing": ("cobrança", "faturamento"),
        "inventory": ("estoque", "controle estoque"),
        "payments": ("pagamentos", "processamento pagamentos"),
        "customer service": ("atendimento", "suporte clientes"),
        "spreadsheets": ("planilhas", "planilhas"),
        "scheduling": ("agendamento", "gestão agendamentos"),
        "accounting": ("contabilidade", "escrituração contábil"),
    }
    for key, pair in _BROAD_ALTERNATIVES.items():
        if key in anchor_en:
            en = anchor_en.replace(key, pair[0], 1)
            old_pt, new_pt = pt_replacements[key]
            pt = anchor_pt.replace(old_pt, new_pt, 1) if old_pt in anchor_pt else anchor_pt
            return en, pt
    return None

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _normalize_brief(brief: str) -> str:
    if not isinstance(brief, str):
        raise PlannerError("O briefing precisa ser um texto.")
    if _CONTROL_RE.search(brief):
        raise PlannerError("O briefing contém caracteres de controle não permitidos.")
    normalized = _SPACE_RE.sub(" ", brief).strip()
    if not normalized:
        raise PlannerError("Informe o mercado, setor, nicho ou problema a investigar.")
    if len(normalized) > BRIEF_MAX:
        raise PlannerError(f"O briefing pode ter no máximo {BRIEF_MAX} caracteres.")
    return normalized


def _fold(value: str) -> str:
    import unicodedata
    return "".join(ch for ch in unicodedata.normalize("NFKD", value.casefold())
                   if not unicodedata.combining(ch))


def _topic_profile(brief: str) -> tuple[str, str, str]:
    """Retorna âncora PT, âncora EN conhecida e indicação de mapeamento."""
    folded = _fold(brief)
    matched = []
    for aliases, english, portuguese in _TOPIC_ALIASES:
        if any(_fold(alias) in folded for alias in aliases):
            matched.append((english, portuguese))
    if matched:
        # No máximo dois conceitos de domínio para que consultas continuem curtas.
        en = " ".join(dict.fromkeys(item[0] for item in matched[:2]))
        pt = " ".join(dict.fromkeys(item[1] for item in matched[:2]))
        return pt, en, "curated"
    words = [_fold(word) for word in _WORD_RE.findall(brief)]
    useful = [word for word in words if word not in _STOPWORDS and len(word) > 2]
    anchor = " ".join(useful[:3] or [word for word in words[:3] if len(word) <= 40])
    if not anchor or len(anchor) > PLANNER_QUERY_MAX:
        anchor = "topic"
    return anchor, "", "briefing_tokens"


def _compact_query(anchor: str, focus: str = "") -> str:
    words = []
    for word in (anchor + " " + focus).split():
        if word.casefold() not in {w.casefold() for w in words}:
            words.append(word)
    # No máximo cinco tokens e 80 caracteres. Não truncamos palavras a meio.
    query = " ".join(words[:5])
    while len(query) > PLANNER_QUERY_MAX and words:
        words.pop()
        query = " ".join(words[:5])
    if not query:
        raise PlannerError("Não foi possível extrair uma consulta curta do briefing.")
    try:
        return hn_search.validar_consulta(query)
    except hn_search.SearchError as exc:
        raise PlannerError(f"Consulta planejada inválida: {exc}") from exc


def _canonical_json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _quality_review(queries: list[dict], decomposition: dict, providers: list[str]) -> dict:
    """Indicadores estruturais transparentes; não tentam medir demanda de mercado."""
    cluster_ids = decomposition["problem_clusters"]
    query_keys = [
        (
            item["provider"],
            (item.get("source_options") or {}).get("site", ""),
            _fold(item["query"]),
        )
        for item in queries
    ]
    unique_count = len(set(query_keys))
    generic_audience_tokens = {
        "small", "business", "businesses", "company", "companies", "owner", "owners",
        "pme", "pmes", "microempresa", "microempresas", "pequena", "pequenas",
        "pequeno", "pequenos", "negocio", "negocios", "operational", "operations",
        "problem", "problems", "problema", "problemas", "market", "mercado",
    }
    audience_tokens = {
        "small", "business", "businesses", "company", "companies", "owner", "owners",
        "pme", "pmes", "microempresa", "microempresas", "pequena", "pequenas",
        "pequeno", "pequenos", "negocio", "negocios",
    }
    audience_only = []
    for item in queries:
        query_tokens = set(re.findall(r"[a-z0-9]+", _fold(item["query"])))
        if query_tokens and query_tokens.issubset(generic_audience_tokens) and query_tokens & audience_tokens:
            audience_only.append(item)
    counts = {
        provider: sum(1 for item in queries if item["provider"] == provider)
        for provider in providers
    }
    per_provider_clusters = {
        provider: sorted({
            item.get("problem_cluster_id") for item in queries
            if item["provider"] == provider and item.get("problem_cluster_id")
        })
        for provider in providers
    }
    expected_cluster_set = set(cluster_ids)
    coverage_ok = all(
        expected_cluster_set.issubset(set(per_provider_clusters.get(provider, [])))
        for provider in providers
    )
    duplicate_count = len(query_keys) - unique_count
    budget_ok = all(
        counts.get(provider, 0) <= discovery.PROVIDER_BUDGETS.get(provider, 100)
        for provider in providers
    )
    source_language_ok = all(
        item.get("provider") != "stackexchange"
        or (
            (item.get("language") == "pt" and (item.get("source_options") or {}).get("site") == "pt.stackoverflow")
            or (item.get("language") == "en" and (item.get("source_options") or {}).get("site") in {"stackoverflow", "serverfault"})
        )
        for item in queries
    )
    valid_dimension_ids = set(research.DIMENSION_BY_ID)
    metadata_ok = all(
        isinstance(item.get("problem_cluster_id"), str) and bool(item["problem_cluster_id"])
        and isinstance(item.get("intent"), str) and bool(item["intent"])
        and isinstance(item.get("source_fit"), str) and bool(item["source_fit"])
        and item.get("dimension_id") in valid_dimension_ids
        for item in queries
    )
    max_query_length = {
        "hn_algolia": PLANNER_QUERY_MAX,
        "github_issues": github_search.QUERY_MAX,
        "stackexchange": stackexchange_search.QUERY_MAX,
    }
    query_limits_ok = all(
        len(item["query"]) <= max_query_length[item["provider"]]
        for item in queries
    )
    mapped = decomposition["profile_id"] != "unmapped_topic"
    checks = [
        {
            "id": "problem_decomposition",
            "status": "pass" if mapped else "warning",
            "detail": (
                "Briefing decomposto por regras explícitas em problemas pesquisáveis."
                if mapped else "Tema sem regra curada; termos originais preservados e revisão humana recomendada."
            ),
        },
        {
            "id": "provider_cluster_coverage",
            "status": "pass" if coverage_ok else "warning",
            "detail": "Cada fonte selecionada recebeu consultas para os clusters previstos."
                    if coverage_ok else "Há clusters sem consulta em uma ou mais fontes selecionadas.",
        },
        {
            "id": "query_specificity",
            "status": "pass" if not audience_only else "warning",
            "detail": "Nenhuma consulta contém somente o nome do público-alvo."
                    if not audience_only else "Há consultas genéricas que pesquisam apenas o público-alvo.",
        },
        {
            "id": "query_uniqueness",
            "status": "pass" if duplicate_count == 0 else "warning",
            "detail": f"{unique_count} consultas únicas de {len(queries)} tarefas; {duplicate_count} duplicadas.",
        },
        {
            "id": "provider_budget",
            "status": "pass" if budget_ok else "warning",
            "detail": "Quantidade de tarefas dentro dos orçamentos locais por provedor."
                    if budget_ok else "O plano excede o orçamento local de pelo menos um provedor.",
        },
        {
            "id": "source_language_alignment",
            "status": "pass" if source_language_ok else "warning",
            "detail": "O site Stack Exchange corresponde ao idioma da consulta."
                    if source_language_ok else "Há consultas Stack Exchange com site incompatível com o idioma declarado.",
        },
        {
            "id": "traceability_metadata",
            "status": "pass" if metadata_ok else "warning",
            "detail": "Todas as tarefas declaram cluster, intenção e adequação da fonte."
                    if metadata_ok else "Uma ou mais tarefas não têm metadados suficientes para auditoria.",
        },
        {
            "id": "query_provider_limits",
            "status": "pass" if query_limits_ok else "warning",
            "detail": "Todas as consultas respeitam o limite de caracteres de sua API."
                    if query_limits_ok else "Uma ou mais consultas excedem o limite configurado para a fonte.",
        },
    ]
    status = "ready" if all(item["status"] == "pass" for item in checks) else "review"
    return {
        "status": status,
        "purpose": "Verificações estruturais do plano; não medem relevância real nem demanda pagante.",
        "checks": checks,
        "query_count": len(queries),
        "unique_query_count": unique_count,
        "duplicate_query_count": duplicate_count,
        "audience_only_query_ids": [item["query_id"] for item in audience_only],
        "counts_by_provider": counts,
        "clusters_by_provider": per_provider_clusters,
        "local_budgets_by_provider": {
            provider: discovery.PROVIDER_BUDGETS.get(provider, 100) for provider in providers
        },
        "source_language_alignment": source_language_ok,
        "traceability_metadata_complete": metadata_ok,
        "query_provider_limits_ok": query_limits_ok,
    }


def build_plan(
    brief: str,
    *,
    since: str | None = None,
    until: str | None = None,
    date_mode: str = "strict",
    results_per_query: int = DEFAULT_RESULTS_PER_QUERY,
    investigation_id: int | None = None,
    sources=DEFAULT_SOURCES,
) -> dict:
    """Decompõe o briefing em consultas por problema e adequadas a cada fonte.

    A função é determinística e offline. Perfis conhecidos usam um catálogo curado;
    temas desconhecidos preservam seus termos e são explicitamente marcados para revisão.
    """
    normalized = _normalize_brief(brief)
    if isinstance(sources, str):
        sources = tuple(part.strip() for part in sources.split(",") if part.strip())
    if not isinstance(sources, (tuple, list, set, frozenset)) or not sources:
        raise PlannerError("Selecione pelo menos uma fonte de pesquisa.")
    if any(not isinstance(source, str) or not source.strip() for source in sources):
        raise PlannerError("Nome de fonte inválido.")
    ordered_sources = sorted(sources) if isinstance(sources, (set, frozenset)) else sources
    normalized_sources = tuple(dict.fromkeys(source.strip() for source in ordered_sources))
    unknown_sources = sorted(set(normalized_sources) - SUPPORTED_SOURCES)
    if unknown_sources:
        raise PlannerError("Fontes sem coletor nesta versão: " + ", ".join(unknown_sources))
    try:
        since, until, date_mode = validar_periodo(since, until, date_mode)
    except InvestigationError as exc:
        raise PlannerError(str(exc)) from exc

    if (isinstance(results_per_query, bool) or not isinstance(results_per_query, int)
            or not 1 <= results_per_query <= hn_search.LIMIT_MAX):
        raise PlannerError(f"--limit precisa ser um inteiro entre 1 e {hn_search.LIMIT_MAX}.")
    if investigation_id is not None and (
        isinstance(investigation_id, bool) or not isinstance(investigation_id, int)
        or investigation_id <= 0
    ):
        raise PlannerError("investigation_id precisa ser um inteiro positivo.")

    decomposition = discovery.decompose_brief(normalized)
    anchor_pt, anchor_en, mapping = _topic_profile(normalized)
    selected_cluster_ids = decomposition["problem_clusters"]
    problem_clusters = []
    for cluster_id in selected_cluster_ids:
        definition = discovery.cluster_definition(cluster_id)
        problem_clusters.append({
            "id": cluster_id,
            "name": definition["label"],
            "description": definition["description"],
        })

    # O perfil amplo de pequenas empresas cobre quatro grupos de problemas,
    # com três consultas amplas e uma consulta posterior de processos manuais.
    default_stages = {
        "billing_finance": "broad",
        "inventory_orders": "broad",
        "customer_channels": "broad",
        "manual_workflows": "deep",
    }
    is_general_smb = decomposition["method"] == "curated_general_operations_profile"
    planned: list[dict] = []
    seen_queries: set[tuple] = set()

    def add_item(*, provider, cluster_id, stage, query, language, facet_name,
                 question, purpose, source_options=None, tags="both", sort_role="primary",
                 variant="source_specific", scope_used=None, source_fit=None,
                 dimension_id="problems_and_impacts", intent="problem_discovery"):

        if provider == "hn_algolia":
            try:
                normalized_query = hn_search.validar_consulta(query)
            except hn_search.SearchError as exc:
                raise PlannerError(f"Consulta planejada inválida para HN: {exc}") from exc
        elif provider == "github_issues":
            try:
                normalized_query = github_search.validate_query(query)
            except github_search.SearchError as exc:
                raise PlannerError(f"Consulta planejada inválida para GitHub: {exc}") from exc
        else:
            try:
                normalized_query = stackexchange_search.validate_query(query)
            except stackexchange_search.SearchError as exc:
                raise PlannerError(f"Consulta planejada inválida para Stack Exchange: {exc}") from exc

        options = dict(source_options or {})
        uniqueness_key = (
            provider, options.get("site", ""), _fold(normalized_query),
        )
        if uniqueness_key in seen_queries:
            return
        seen_queries.add(uniqueness_key)
        cluster_label = discovery.cluster_definition(cluster_id)["label"]
        planned.append({
            "query_id": f"Q{len(planned) + 1:02d}",
            "stage": stage,
            "facet_id": f"{provider}_{cluster_id}_{dimension_id}_{sort_role}",
            "facet": facet_name or cluster_label,
            "problem_cluster_id": cluster_id,
            "dimension_id": dimension_id,
            "intent": intent,
            "query_role": sort_role,
            "question": question,
            "purpose": purpose,
            "provider": provider,
            "query": normalized_query,
            "language": language,
            "variant": variant,
            "scope_used": scope_used or cluster_id,
            "scope_truncated": False,
            "tags": tags,
            "limit": min(results_per_query, 30) if provider != "hn_algolia" else results_per_query,
            "source_options": options,
            "source_fit": source_fit or {
                "hn_algolia": "discussões públicas; sinal qualitativo",
                "github_issues": "issues de software; fricção técnica ou pedido de funcionalidade",
                "stackexchange": "perguntas técnicas; dificuldade de implementação ou operação",
            }[provider],
        })

    if decomposition["profile_id"] == "unmapped_topic":
        # Para temas não reconhecidos, não inventa setor, tradução, segmento ou
        # cluster. Expande apenas o foco da consulta (dor, processo, ferramentas,
        # alternativas, integração e contraevidência) em torno dos termos originais.
        fallback_query = discovery.fallback_query(normalized)
        fallback_language = discovery.fallback_language(normalized)
        if not fallback_query:
            raise PlannerError("Não foi possível preservar termos pesquisáveis do briefing.")

        def query_with_focus(focus: str, provider: str) -> str:
            limits = {
                "hn_algolia": PLANNER_QUERY_MAX,
                "github_issues": github_search.QUERY_MAX,
                "stackexchange": stackexchange_search.QUERY_MAX,
            }
            words = fallback_query.split()
            focus_words = focus.split()
            max_length = limits[provider]
            while len(words) > 1:
                candidate = " ".join(dict.fromkeys(words + focus_words))
                if len(candidate) <= max_length:
                    return candidate
                words.pop()
            candidate = " ".join(dict.fromkeys(words + focus_words))
            if len(candidate) <= max_length:
                return candidate
            raise PlannerError(
                f"Não foi possível preservar pelo menos um termo original do briefing "
                f"dentro do limite de consulta de {provider}."
            )

        generic_facets = {
            "problems_and_impacts": ("Problemas e impactos", "Quais problemas, dificuldades ou consequências são relatados?"),
            "workflows_and_processes": ("Processos e trabalho manual", "Quais processos, tarefas manuais ou improvisos aparecem?"),
            "current_solutions": ("Ferramentas e soluções atuais", "Quais ferramentas, sistemas ou soluções são usados atualmente?"),
            "competitors_and_substitutes": ("Alternativas e substitutos", "Quais produtos, alternativas ou substitutos são mencionados?"),
            "adoption_and_integration": ("Integrações e barreiras", "Quais dificuldades de integração, adoção ou implementação aparecem?"),
            "counterevidence_and_risks": ("Contraevidências", "Que relatos indicam que as soluções atuais funcionam ou que o problema não é relevante?"),
        }
        for provider in normalized_sources:
            for dimension_id, focus, intent, stage in research.GENERIC_QUERY_FOCI[fallback_language]:
                facet_name, question = generic_facets[dimension_id]
                query = query_with_focus(focus, provider)
                if provider == "hn_algolia":
                    source_options = None
                    source_fit = "discussões públicas de tecnologia; sinal exploratório, não amostra de compradores"
                    tags = "both"
                elif provider == "github_issues":
                    source_options = {"sort": "comments" if dimension_id in {
                        "adoption_and_integration", "counterevidence_and_risks"} else "best"}
                    source_fit = "issues de software público; útil para fricção técnica e pedidos, não para medir prevalência"
                    tags = "both"
                else:
                    site = "pt.stackoverflow" if fallback_language == "pt" else "stackoverflow"
                    source_options = {"site": site, "sort": "votes" if dimension_id == "counterevidence_and_risks" else "relevance"}
                    source_fit = "perguntas técnicas; sinal de implementação, não representação de compradores"
                    tags = "both"
                add_item(
                    provider=provider,
                    cluster_id="unmapped_topic",
                    stage=stage,
                    query=query,
                    language=fallback_language,
                    facet_name=f"{facet_name} — {provider}",
                    question=question,
                    purpose=(
                        f"Busca exploratória do tema original com foco em {facet_name.casefold()}; "
                        "não afirma que o problema exista nem traduz termos do domínio por suposição."
                    ),
                    source_options=source_options,
                    tags=tags,
                    sort_role=dimension_id,
                    source_fit=source_fit,
                    dimension_id=dimension_id,
                    intent=intent,
                )
    else:
        for cluster_id in selected_cluster_ids:
            cluster = discovery.cluster_definition(cluster_id)
            base_stage = default_stages.get(cluster_id, "broad") if is_general_smb else "broad"
            for provider in normalized_sources:
                spec = cluster["queries"][provider]
                add_item(
                    provider=provider, cluster_id=cluster_id, stage=base_stage,
                    query=spec["query"], language=spec["language"],
                    facet_name=f"{cluster['label']} — {provider}",
                    question=cluster["question"], purpose=cluster["purpose"],
                    source_options={key: value for key, value in spec.items() if key not in {"query", "language", "tags"}},
                    tags=spec.get("tags", "both"),
                    source_fit={
                        "hn_algolia": "discussões comunitárias; sinal de linguagem e interesse",
                        "github_issues": "problemas reportados por usuários/contribuidores de software público",
                        "stackexchange": "perguntas técnicas; amostra de desenvolvedores e profissionais técnicos",
                    }[provider],
                    dimension_id=(
                        "adoption_and_integration" if cluster_id == "cloud_resource_hygiene"
                        else "workflows_and_processes"
                    ),
                    intent="problem_discovery",
                )

        # Para um problema específico, adiciona uma consulta de aprofundamento
        # por fonte sobre o primeiro cluster detectado; o perfil SMB amplo já usa
        # seu quarto cluster como etapa deep e não amplia desnecessariamente as cotas.
        if not is_general_smb:
            first_cluster_id = selected_cluster_ids[0]
            cluster = discovery.cluster_definition(first_cluster_id)
            for provider in normalized_sources:
                spec = cluster["followups"].get(provider)
                if not spec:
                    continue
                add_item(
                    provider=provider, cluster_id=first_cluster_id, stage="deep",
                    query=spec["query"], language=spec["language"],
                    facet_name=f"Aprofundamento — {cluster['label']} — {provider}",
                    question=cluster["question"],
                    purpose=cluster["purpose"] + " Consulta de aprofundamento com formulação alternativa.",
                    source_options={key: value for key, value in spec.items() if key not in {"query", "language", "tags"}},
                    tags=spec.get("tags", "both"), sort_role="followup",
                    dimension_id=(
                        "adoption_and_integration" if first_cluster_id == "cloud_resource_hygiene"
                        else "problems_and_impacts"
                    ),
                    intent="problem_discovery",
                )

    if not planned:
        raise PlannerError("O plano não gerou nenhuma consulta executável.")

    providers = list(normalized_sources)
    counts_by_provider = {
        provider: sum(1 for item in planned if item["provider"] == provider)
        for provider in providers
    }
    broad_count = sum(1 for item in planned if item["stage"] == "broad")
    deep_count = sum(1 for item in planned if item["stage"] == "deep")
    source_profiles = {
        "hn_algolia": {
            "geographic_scope": "international",
            "language_bias": "predominantly English technology community",
            "research_role": "qualitative discussion discovery",
            "representative_of_brazilian_smbs": False,
            "limitations": ["Discussões de tecnologia; não representam pequenas empresas brasileiras."],
        },
        "github_issues": {
            "geographic_scope": "international public software projects",
            "language_bias": "mixed, often English",
            "research_role": "bugs, technical friction and feature requests",
            "representative_of_brazilian_smbs": False,
            "limitations": ["Issues públicas são relatos de projetos de software, não amostra de compradores."],
        },
        "stackexchange": {
            "geographic_scope": "international and Portuguese technical communities",
            "language_bias": "depends on selected site; Portuguese site is explicitly selected for Brazil-specific clusters",
            "research_role": "technical questions and implementation friction",
            "representative_of_brazilian_smbs": False,
            "limitations": ["Perguntas técnicas não medem prevalência do problema nem disposição a pagar."],
        },
    }
    quality_review = _quality_review(planned, decomposition, providers)
    payload = {
        "plan_version": PLAN_VERSION,
        "brief": normalized,
        "investigation_id": investigation_id,
        "temporal_filter": {"since": since, "until": until, "date_mode": date_mode},
        "provider": hn_search.PROVIDER if hn_search.PROVIDER in providers else providers[0],
        "providers": providers,
        "decomposition": decomposition,
        "problem_clusters": problem_clusters,
        "query_strategy": {
            "stages": ["broad", "deep"],
            "broad_queries": broad_count,
            "deep_queries": deep_count,
            "counts_by_provider": counts_by_provider,
            "topic_mapping": mapping,
            "topic_anchor_pt": anchor_pt,
            "topic_anchor_en": anchor_en or None,
            "decomposition_method": decomposition["method"],
            "unique_query_count": quality_review["unique_query_count"],
            "max_query_characters": {
                "hn_algolia": PLANNER_QUERY_MAX,
                "github_issues": github_search.QUERY_MAX,
                "stackexchange": stackexchange_search.QUERY_MAX,
            },
            "bilingual_expansion": "source_and_site_specific_curated_queries; no guessed translation",
        },
        "source_profiles": {key: source_profiles[key] for key in providers},
        "market_research_plan": research.build_market_research_plan(
            topic=normalized,
            language=discovery.fallback_language(normalized),
            decomposition=decomposition,
            providers=providers,
            queries=planned,
        ),
        "quality_review": quality_review,
        "query_count": len(planned),
        "facets": problem_clusters,
        "queries": planned,
        "limitations": [
            "Decomposição baseada em catálogo determinístico e aliases explícitos; não é interpretação semântica geral.",
            "Clusters de um perfil amplo são hipóteses de pesquisa, não afirmações sobre prevalência.",
            "GitHub Issues representa problemas em software público; Stack Exchange representa comunidades técnicas.",
            "A seleção do Stack Overflow em português melhora o idioma da consulta, mas não torna a amostra representativa de empresas brasileiras.",
            "Resultados são pistas qualitativas; não provam mercado, causalidade, orçamento ou disposição a pagar.",
            "Consultas desconhecidas preservam termos originais e exigem revisão humana; traduções não são inventadas.",
            "A qualidade estrutural do plano não substitui a avaliação humana dos resultados coletados.",
            "A prévia não executa pesquisas, não consome cotas e não altera documentos já armazenados.",
        ],
    }
    payload["plan_hash"] = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    return payload

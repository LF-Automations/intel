"""Enriquecimento semântico do planejador via Groq, com governança local.

O modelo recebe somente o tema e metadados públicos do plano determinístico.
Não recebe documentos, evidências, banco de dados ou arquivos locais. Todas as
saídas são hipóteses de pesquisa e passam por validação local antes de entrar
no plano executável.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from copy import deepcopy
from intel import governance, github_search, hn_search, safehttp, stackexchange_search
from intel.collector.registry import validate_source_options
from intel.planner import discovery, research
from intel.textutil import sanitize_terminal

PROVIDER = "groq_llm"
MODEL = "openai/gpt-oss-20b"
PROMPT_VERSION = "1.0"
ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
MAX_SEMANTIC_QUERIES = 10
MAX_SEGMENTS = 6
MAX_WORKFLOWS = 8
MAX_PROBLEMS = 8
MAX_QUESTIONS = 20
MAX_UNKNOWNS = 10
MAX_COMPLETION_TOKENS = 8192
REASONING_EFFORT = "low"


class SemanticPlannerError(Exception):
    """Erro seguro de configuração, transporte ou validação semântica."""


def _groq_error_message(exc: safehttp.HttpStatusError, api_key: str = "") -> str:
    """Extrai somente error.message de uma resposta JSON, com redação segura."""
    if not exc.body:
        return ""
    try:
        payload = json.loads(exc.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ""
    error = payload.get("error") if isinstance(payload, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str) or not message.strip():
        return ""
    message = " ".join(sanitize_terminal(message).split())
    message = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [CHAVE REDIGIDA]", message)
    if api_key:
        message = message.replace(api_key, "[CHAVE REDIGIDA]")
    return message[:400]


def _string(value, field: str, *, maximum: int = 500) -> str:
    if not isinstance(value, str):
        raise SemanticPlannerError(f"Campo semântico '{field}' precisa ser texto.")
    cleaned = " ".join(value.split()).strip()
    if not cleaned or len(cleaned) > maximum:
        raise SemanticPlannerError(
            f"Campo semântico '{field}' precisa ter entre 1 e {maximum} caracteres."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise SemanticPlannerError(f"Campo semântico '{field}' contém caracteres de controle.")
    return cleaned


def _string_list(value, field: str, *, maximum_items: int = 8,
                 maximum_text: int = 220, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum_items:
        raise SemanticPlannerError(f"Campo semântico '{field}' precisa ser uma lista válida.")
    if not value and not allow_empty:
        raise SemanticPlannerError(f"Campo semântico '{field}' não pode ser vazio.")
    result = []
    seen = set()
    for index, item in enumerate(value, start=1):
        text = _string(item, f"{field}[{index}]", maximum=maximum_text)
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _query_capacity(plan: dict) -> dict[str, int]:
    """Capacidade restante por fonte, respeitando os tetos locais do planejador."""
    current = {
        provider: sum(1 for item in plan.get("queries", []) if item.get("provider") == provider)
        for provider in plan.get("providers", [])
    }
    return {
        provider: max(0, discovery.PROVIDER_BUDGETS.get(provider, 0) - count)
        for provider, count in current.items()
    }


def _schema(query_capacity: dict[str, int]) -> dict:
    """JSON Schema estrito: todos os campos são obrigatórios e sem extras."""
    provider_values = sorted(provider for provider, remaining in query_capacity.items() if remaining > 0)
    # O JSON Schema strict não aceita enum vazio. Se não houver espaço para novas
    # consultas, o sentinela força queries=[] e é rejeitado pela validação local.
    if not provider_values:
        provider_values = ["__no_query_capacity__"]

    def obj(properties: dict) -> dict:
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }

    def arr(item_schema: dict) -> dict:
        return {"type": "array", "items": item_schema}

    text = {"type": "string"}
    enum_dim = {"type": "string", "enum": [item["id"] for item in research.DIMENSIONS]}
    enum_provider = {"type": "string", "enum": provider_values}
    enum_language = {"type": "string", "enum": ["pt", "en"]}
    enum_tags = {"type": "string", "enum": ["story", "comment", "both"]}
    enum_fit = {
        "type": "string",
        "enum": [
            "software_solvable_candidate",
            "software_supported_candidate",
            "not_primarily_software_candidate",
        ],
    }
    return obj({
        "market_interpretation": text,
        "candidate_segments": arr(obj({
            "name": text,
            "description": text,
            "possible_buyer_roles": arr(text),
            "why_investigate": text,
        })),
        "workflow_hypotheses": arr(obj({
            "name": text,
            "actors": arr(text),
            "steps": arr(text),
            "digital_artifacts": arr(text),
            "opportunity_to_investigate": text,
        })),
        "problem_hypotheses": arr(obj({
            "problem": text,
            "affected_roles": arr(text),
            "workflow": text,
            "possible_impacts": arr(text),
            "candidate_fit": enum_fit,
            "fit_rationale": text,
            "validation_question": text,
        })),
        "research_questions": arr(obj({
            "dimension_id": enum_dim,
            "question": text,
            "purpose": text,
        })),
        "queries": arr(obj({
            "dimension_id": enum_dim,
            "provider": enum_provider,
            "query": text,
            "language": enum_language,
            "tags": enum_tags,
            "question": text,
            "purpose": text,
        })),
        "unknowns": arr(text),
    })


def _messages(plan: dict, query_capacity: dict[str, int]) -> list[dict]:
    market_plan = plan["market_research_plan"]
    dimensions = [
        {"id": item["id"], "title": item["title"], "question": item["question"]}
        for item in market_plan["research_dimensions"]
    ]
    providers = [
        {
            "id": item["provider"],
            "family": item["family"],
            "label": item["label"],
            "coverage": item["coverage"],
            "limitation": item["limitation"],
        }
        for item in market_plan["source_strategy"]["connected_sources"]
    ]
    context = {
        "topic": plan["brief"],
        "detected_language": market_plan["input"]["language"],
        "curated_profile": plan["decomposition"].get("profile_id"),
        "known_problem_cluster_labels": [item["name"] for item in plan.get("problem_clusters", [])],
        "research_dimensions": dimensions,
        "available_search_providers": providers,
        "remaining_query_capacity_by_provider": {
            provider: remaining for provider, remaining in query_capacity.items() if remaining > 0
        },
        "current_source_limit": (
            "Somente os provedores listados estão conectados. Gere consultas apenas para provedores "
            "com capacidade restante positiva; respeite exatamente remaining_query_capacity_by_provider. "
            "Se o mapa estiver vazio, gere queries vazio. As fontes atuais são comunidades técnicas/issue "
            "trackers, não amostras representativas de compradores."
        ),
    }
    system = (
        "Você é um planejador de pesquisa de mercado para descobrir oportunidades solucionáveis "
        "ou apoiáveis por software e TI. Sua tarefa é formular hipóteses e perguntas de pesquisa, "
        "não afirmar fatos sobre o mercado. O tema pode ser pouco conhecido. Decomponha-o em "
        "segmentos candidatos, papéis, processos, problemas possíveis, adequação tecnológica e "
        "consultas específicas. Não invente nomes de empresas, produtos, preços, estatísticas, "
        "geografia, tamanho do mercado, clientes reais ou evidências. Não trate inferências como "
        "descobertas. Não deduza Brasil a partir do português. Preserve o idioma do tema nas "
        "consultas sempre que possível; use inglês somente quando for tecnicamente apropriado. "
        "Não produza consultas para fontes que não estejam listadas. Prefira consultas curtas, "
        "concretas e diferentes entre dimensões. Procure também alternativas satisfatórias e "
        "contraevidências. A adequação tecnológica é uma hipótese, não uma conclusão comercial. "
        "Retorne apenas o objeto JSON que obedece ao esquema fornecido. Limites máximos: 6 segmentos, "
        "8 fluxos, 8 problemas, 20 perguntas, 10 consultas e 10 desconhecidos. Não tente preencher "
        "todos os máximos: priorize cobertura equilibrada e itens distintos. Como alvo prático, "
        "produza até 5 segmentos, 5 fluxos, 5 problemas, 12 perguntas, até 8 consultas (sem exceder "
        "a capacidade disponível) e até 6 desconhecidos. Seja conciso: descrições e justificativas "
        "devem ter normalmente uma ou duas frases; consultas devem ser curtas e específicas. "
        "Todos os campos obrigatórios devem estar presentes, mesmo quando uma lista precisar ficar vazia."
    )
    user = (
        "Crie a decomposição semântica inicial deste tema. Todos os itens são candidatos de "
        "investigação, nunca fatos verificados. Para cada problema, justifique a classe de "
        "adequação a software e formule uma pergunta para testá-la. Gere até 10 consultas, "
        "distribuídas prioritariamente entre dimensões ainda importantes, usando apenas os "
        "provedores disponíveis.\n\nCONTEXTO:\n"
        + json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _call_model(conn, plan: dict, *, investigation_id=None, environ=None, now=None) -> tuple[dict, dict, dict[str, int]]:
    environ = os.environ if environ is None else environ
    api_key = environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise SemanticPlannerError("Defina GROQ_API_KEY no ambiente antes do enriquecimento semântico.")
    query_capacity = _query_capacity(plan)
    schema = _schema(query_capacity)
    try:
        governance.authorize(
            conn, PROVIDER, {"request": 1}, investigation_id=investigation_id,
            note="planejamento semântico; somente tema e metadados do plano",
            now=now, environ=environ,
        )
    except governance.GovernanceError as exc:
        raise SemanticPlannerError(str(exc)) from exc

    payload = {
        "model": MODEL,
        "messages": _messages(plan, query_capacity),
        "temperature": 0.1,
        "reasoning_effort": REASONING_EFFORT,
        "max_completion_tokens": MAX_COMPLETION_TOKENS,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "intel_market_research_semantic_enrichment",
                "strict": True,
                "schema": schema,
            },
        },
    }
    policy = safehttp.HttpPolicy(
        allowed_schemes=("https",),
        allowed_ports=(443,),
        allowed_hosts=frozenset({"api.groq.com"}),
        allowed_content_types=("application/json",),
        max_bytes=256_000,
        timeout=20,
        total_timeout=45,
        max_redirects=0,
        user_agent="intel-market-research/0.1",
    )
    try:
        response = safehttp.post_json(
            ENDPOINT, payload, policy,
            headers={"Authorization": f"Bearer {api_key}"},
        )
    except safehttp.HttpStatusError as exc:
        if exc.status == 429:
            raw_retry = (exc.headers or {}).get("retry-after", "60")
            try:
                retry_after = max(1, min(7 * 86400, int(float(raw_retry))))
            except (TypeError, ValueError):
                retry_after = 60
            governance.defer_provider(conn, PROVIDER, retry_after, "HTTP 429 da API Groq", now=now)
            raise SemanticPlannerError(
                f"Groq limitou a requisição (HTTP 429). Pausa local registrada por {retry_after}s."
            ) from exc
        if exc.status in (401, 403):
            raise SemanticPlannerError("Groq recusou a chave ou a permissão (HTTP 401/403).") from exc
        if exc.status == 400:
            detail = _groq_error_message(exc, api_key)
            suffix = f": {detail}" if detail else " (sem mensagem JSON de erro legível)"
            raise SemanticPlannerError(f"Groq rejeitou os parâmetros da requisição (HTTP 400){suffix}.") from exc
        raise SemanticPlannerError(f"Falha HTTP {exc.status} ao consultar Groq.") from exc
    except safehttp.HttpError as exc:
        raise SemanticPlannerError(f"Falha de comunicação com Groq: {exc}") from exc

    try:
        choices = response.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict):
            raise ValueError("resposta sem escolha válida")
        message = choice.get("message")
        if isinstance(message, dict) and message.get("refusal"):
            raise ValueError("o modelo recusou o pedido")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("resposta sem conteúdo textual")
        generated = json.loads(content)
        if not isinstance(generated, dict):
            raise ValueError("a resposta JSON não é um objeto")
        if choice.get("finish_reason") == "length":
            raise ValueError("resposta truncada pelo limite de tokens")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise SemanticPlannerError(f"Resposta estruturada do modelo inválida: {exc}") from exc

    usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
    metadata = {
        "provider": PROVIDER,
        "model": response.get("model") or MODEL,
        "prompt_version": PROMPT_VERSION,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
    }
    return generated, metadata, query_capacity


def _validate_generated(data: dict, query_capacity: dict[str, int]) -> dict:
    if not isinstance(data, dict):
        raise SemanticPlannerError("A resposta semântica precisa ser um objeto JSON.")
    allowed = {
        "market_interpretation", "candidate_segments", "workflow_hypotheses",
        "problem_hypotheses", "research_questions", "queries", "unknowns",
    }
    if set(data) != allowed:
        missing = sorted(allowed - set(data))
        extra = sorted(set(data) - allowed)
        raise SemanticPlannerError(
            "Campos da resposta semântica inválidos; ausentes: "
            + ", ".join(missing) + "; extras: " + ", ".join(extra)
        )
    result = {"market_interpretation": _string(data["market_interpretation"], "market_interpretation", maximum=1200)}

    segments = data["candidate_segments"]
    if not isinstance(segments, list) or len(segments) > MAX_SEGMENTS:
        raise SemanticPlannerError("candidate_segments excede o limite permitido.")
    result["candidate_segments"] = []
    for index, item in enumerate(segments, 1):
        if not isinstance(item, dict) or set(item) != {"name", "description", "possible_buyer_roles", "why_investigate"}:
            raise SemanticPlannerError(f"Segmento candidato #{index} possui estrutura inválida.")
        result["candidate_segments"].append({
            "name": _string(item["name"], f"segmento[{index}].name", maximum=160),
            "description": _string(item["description"], f"segmento[{index}].description", maximum=420),
            "possible_buyer_roles": _string_list(item["possible_buyer_roles"], f"segmento[{index}].possible_buyer_roles", maximum_items=5),
            "why_investigate": _string(item["why_investigate"], f"segmento[{index}].why_investigate", maximum=420),
        })

    workflows = data["workflow_hypotheses"]
    if not isinstance(workflows, list) or len(workflows) > MAX_WORKFLOWS:
        raise SemanticPlannerError("workflow_hypotheses excede o limite permitido.")
    result["workflow_hypotheses"] = []
    for index, item in enumerate(workflows, 1):
        if not isinstance(item, dict) or set(item) != {"name", "actors", "steps", "digital_artifacts", "opportunity_to_investigate"}:
            raise SemanticPlannerError(f"Fluxo hipotético #{index} possui estrutura inválida.")
        result["workflow_hypotheses"].append({
            "name": _string(item["name"], f"workflow[{index}].name", maximum=180),
            "actors": _string_list(item["actors"], f"workflow[{index}].actors", maximum_items=6),
            "steps": _string_list(item["steps"], f"workflow[{index}].steps", maximum_items=8),
            "digital_artifacts": _string_list(item["digital_artifacts"], f"workflow[{index}].digital_artifacts", maximum_items=8, allow_empty=True),
            "opportunity_to_investigate": _string(item["opportunity_to_investigate"], f"workflow[{index}].opportunity_to_investigate", maximum=420),
        })

    problems = data["problem_hypotheses"]
    fits = {"software_solvable_candidate", "software_supported_candidate", "not_primarily_software_candidate"}
    if not isinstance(problems, list) or len(problems) > MAX_PROBLEMS:
        raise SemanticPlannerError("problem_hypotheses excede o limite permitido.")
    result["problem_hypotheses"] = []
    for index, item in enumerate(problems, 1):
        fields = {"problem", "affected_roles", "workflow", "possible_impacts", "candidate_fit", "fit_rationale", "validation_question"}
        if (not isinstance(item, dict) or set(item) != fields
                or not isinstance(item.get("candidate_fit"), str)
                or item["candidate_fit"] not in fits):
            raise SemanticPlannerError(f"Hipótese de problema #{index} possui estrutura ou adequação inválida.")
        result["problem_hypotheses"].append({
            "problem": _string(item["problem"], f"problem[{index}].problem", maximum=420),
            "affected_roles": _string_list(item["affected_roles"], f"problem[{index}].affected_roles", maximum_items=6),
            "workflow": _string(item["workflow"], f"problem[{index}].workflow", maximum=220),
            "possible_impacts": _string_list(item["possible_impacts"], f"problem[{index}].possible_impacts", maximum_items=6),
            "candidate_fit": item["candidate_fit"],
            "fit_rationale": _string(item["fit_rationale"], f"problem[{index}].fit_rationale", maximum=420),
            "validation_question": _string(item["validation_question"], f"problem[{index}].validation_question", maximum=420),
        })

    dimension_ids = {item["id"] for item in research.DIMENSIONS}
    questions = data["research_questions"]
    if not isinstance(questions, list) or len(questions) > MAX_QUESTIONS:
        raise SemanticPlannerError("research_questions excede o limite permitido.")
    result["research_questions"] = []
    for index, item in enumerate(questions, 1):
        if not isinstance(item, dict) or set(item) != {"dimension_id", "question", "purpose"}:
            raise SemanticPlannerError(f"Pergunta #{index} possui estrutura inválida.")
        if not isinstance(item["dimension_id"], str) or item["dimension_id"] not in dimension_ids:
            raise SemanticPlannerError(f"Pergunta #{index} refere dimensão desconhecida.")
        result["research_questions"].append({
            "dimension_id": item["dimension_id"],
            "question": _string(item["question"], f"question[{index}]", maximum=420),
            "purpose": _string(item["purpose"], f"purpose[{index}]", maximum=420),
        })

    queries = data["queries"]
    if not isinstance(queries, list) or len(queries) > MAX_SEMANTIC_QUERIES:
        raise SemanticPlannerError(f"queries excede o limite de {MAX_SEMANTIC_QUERIES}.")
    result["queries"] = []
    query_counts = {}
    for index, item in enumerate(queries, 1):
        if not isinstance(item, dict) or set(item) != {
            "dimension_id", "provider", "query", "language", "tags", "question", "purpose"
        }:
            raise SemanticPlannerError(f"Consulta semântica #{index} possui estrutura inválida.")
        if not isinstance(item["dimension_id"], str) or item["dimension_id"] not in dimension_ids:
            raise SemanticPlannerError(f"Consulta semântica #{index} refere dimensão desconhecida.")
        provider = item["provider"]
        if not isinstance(provider, str) or query_capacity.get(provider, 0) <= 0:
            raise SemanticPlannerError(f"Consulta semântica #{index} escolheu provedor sem capacidade restante no plano.")
        if item["language"] not in {"pt", "en"} or item["tags"] not in {"story", "comment", "both"}:
            raise SemanticPlannerError(f"Consulta semântica #{index} tem idioma ou filtro inválido.")
        query = _string(item["query"], f"query[{index}]", maximum=180)
        try:
            if item["provider"] == "hn_algolia":
                query = hn_search.validar_consulta(query)
            elif item["provider"] == "github_issues":
                query = github_search.validate_query(query)
            elif item["provider"] == "stackexchange":
                query = stackexchange_search.validate_query(query)
        except ValueError as exc:
            raise SemanticPlannerError(f"Consulta semântica #{index} é inválida: {exc}") from exc
        query_counts[provider] = query_counts.get(provider, 0) + 1
        if query_counts[provider] > query_capacity.get(provider, 0):
            raise SemanticPlannerError(
                f"O modelo excedeu a capacidade restante de consultas para {provider}."
            )
        result["queries"].append({
            "dimension_id": item["dimension_id"],
            "provider": item["provider"],
            "query": query,
            "language": item["language"],
            "tags": item["tags"],
            "question": _string(item["question"], f"query[{index}].question", maximum=420),
            "purpose": _string(item["purpose"], f"query[{index}].purpose", maximum=420),
        })

    result["unknowns"] = _string_list(data["unknowns"], "unknowns", maximum_items=MAX_UNKNOWNS, allow_empty=True)
    return result


def _append_query_tasks(plan: dict, semantic_queries: list[dict]) -> int:
    from intel.planner.core import _quality_review

    queries = plan["queries"]
    capacity = _query_capacity(plan)
    added_by_provider = {}
    added_count = 0
    existing = {
        (item["provider"], (item.get("source_options") or {}).get("site", ""), item["query"].casefold())
        for item in queries
    }
    for semantic in semantic_queries:
        provider = semantic["provider"]
        added_by_provider[provider] = added_by_provider.get(provider, 0)
        if added_by_provider[provider] >= capacity.get(provider, 0):
            raise SemanticPlannerError(
                f"O plano excederia o limite local de consultas do provedor {provider}."
            )
        options = {}
        if provider == "github_issues":
            options = {"sort": "best"}
        elif provider == "stackexchange":
            options = {
                "site": "pt.stackoverflow" if semantic["language"] == "pt" else "stackoverflow",
                "sort": "relevance",
            }
        options = validate_source_options(provider, options)
        provider_limits = [item.get("limit", 20) for item in queries if item.get("provider") == provider]
        result_limit = max(provider_limits, default=20)
        uniqueness = (provider, options.get("site", ""), semantic["query"].casefold())
        if uniqueness in existing:
            continue
        existing.add(uniqueness)
        added_by_provider[provider] += 1
        index = len(queries) + 1
        facet = next(item for item in research.DIMENSIONS if item["id"] == semantic["dimension_id"])
        stage = "broad" if semantic["dimension_id"] in {
            "market_context", "segments_and_buyers", "workflows_and_processes",
            "problems_and_impacts", "technology_fit",
        } else "deep"
        source_fit = {
            "hn_algolia": "discussões técnicas públicas; pista qualitativa, não amostra de compradores",
            "github_issues": "issues públicas de software; fricção técnica e pedidos, não prevalência",
            "stackexchange": "perguntas técnicas; dificuldades de implementação, não prevalência comercial",
        }[provider]
        queries.append({
            "query_id": f"Q{index:02d}",
            "stage": stage,
            "facet_id": f"{provider}_semantic_{semantic['dimension_id']}_{index}",
            "facet": f"Pesquisa semântica — {facet['title']}",
            "problem_cluster_id": "unmapped_topic",
            "dimension_id": semantic["dimension_id"],
            "intent": "semantic_market_research",
            "query_role": "semantic_candidate",
            "question": semantic["question"],
            "purpose": semantic["purpose"],
            "provider": provider,
            "query": semantic["query"],
            "language": semantic["language"],
            "variant": "facet",
            "scope_used": "semantic_enrichment",
            "scope_truncated": False,
            "tags": semantic["tags"],
            "limit": result_limit,
            "source_options": options,
            "source_fit": source_fit,
        })
        added_count += 1

    providers = plan["providers"]
    counts = {provider: sum(1 for item in queries if item["provider"] == provider) for provider in providers}
    broad = sum(1 for item in queries if item["stage"] == "broad")
    deep = sum(1 for item in queries if item["stage"] == "deep")
    plan["query_count"] = len(queries)
    plan["query_strategy"].update({
        "broad_queries": broad,
        "deep_queries": deep,
        "counts_by_provider": counts,
        "unique_query_count": len({
            (item["provider"], (item.get("source_options") or {}).get("site", ""), item["query"].casefold())
            for item in queries
        }),
    })
    plan["quality_review"] = _quality_review(queries, plan["decomposition"], providers)
    return added_count


def _apply_enrichment(plan: dict, generated: dict, metadata: dict) -> dict:
    result = deepcopy(plan)
    enriched = _validate_generated(generated, metadata["query_capacity"])
    market = result["market_research_plan"]
    market["market_discovery"]["candidate_segments"] = [
        {**item, "status": "unverified_model_hypothesis", "not_a_finding": True}
        for item in enriched["candidate_segments"]
    ]
    market["market_discovery"]["workflow_hypotheses"] = [
        {**item, "evidence_status": "unverified_hypothesis", "not_a_finding": True}
        for item in enriched["workflow_hypotheses"]
    ]
    market["market_discovery"]["actual_segments"] = []
    market["market_discovery"]["actual_segments_status"] = (
        "Nenhum segmento foi confirmado por evidência; a lista candidate_segments contém apenas hipóteses geradas pelo modelo."
    )
    next_id = 1 + max(
        [int(re.search(r"(\d+)$", item.get("id", "0")).group(1))
         for item in market["problem_hypotheses"]
         if isinstance(item, dict) and re.search(r"(\d+)$", item.get("id", ""))] or [0]
    )
    for index, item in enumerate(enriched["problem_hypotheses"], 1):
        market["problem_hypotheses"].append({
            "id": f"semantic_problem_{next_id + index - 1}",
            "label": item["problem"],
            "statement": item["problem"],
            "affected_roles": item["affected_roles"],
            "workflow_hypothesis": item["workflow"],
            "possible_impacts": item["possible_impacts"],
            "candidate_fit": item["candidate_fit"],
            "fit_rationale": item["fit_rationale"],
            "validation_question": item["validation_question"],
            "evidence_status": "unverified_hypothesis",
            "not_a_finding": True,
            "origin": "llm_semantic_enrichment",
        })
    questions_by_dimension = {item["id"]: [] for item in market["research_dimensions"]}
    for question in enriched["research_questions"]:
        questions_by_dimension[question["dimension_id"]].append(question)
    for dimension in market["research_dimensions"]:
        dimension["semantic_questions"] = questions_by_dimension[dimension["id"]]

    market["technology_fit_framework"]["status"] = "semantic_candidate_assessments_not_verified"
    market["planning"].update({
        "method": "deterministic_plus_llm_semantic_enrichment_v1",
        "semantic_enrichment": "completed",
        "semantic_enrichment_required": False,
        "interpretation_status": "model_generated_hypotheses_not_verified",
        "confidence": "candidate_market_interpretation_requires_source_validation",
        "market_interpretation_hypothesis": enriched["market_interpretation"],
        "semantic_provider": metadata["provider"],
        "semantic_model": metadata["model"],
        "semantic_prompt_version": metadata["prompt_version"],
    })
    market["planning"]["assumptions"] = list(market["planning"].get("assumptions", [])) + [
        "A decomposição semântica foi gerada por modelo de linguagem; segmentos, fluxos e problemas são hipóteses não verificadas."
    ]
    market["execution_readiness"]["semantic_enrichment"] = "completed"
    market["execution_readiness"]["semantic_query_count"] = len(enriched["queries"])
    market["execution_readiness"]["semantic_unknowns"] = enriched["unknowns"]
    market["limitations"].append(
        "A interpretação semântica e os candidatos foram gerados por modelo de linguagem; não constituem evidência de mercado e precisam ser confrontados com fontes."
    )
    added_query_tasks = _append_query_tasks(result, enriched["queries"])
    result["semantic_enrichment"] = {
        **{key: value for key, value in metadata.items() if key != "query_capacity"},
        "market_interpretation": enriched["market_interpretation"],
        "candidate_segment_count": len(enriched["candidate_segments"]),
        "workflow_hypothesis_count": len(enriched["workflow_hypotheses"]),
        "problem_hypothesis_count": len(enriched["problem_hypotheses"]),
        "research_question_count": len(enriched["research_questions"]),
        "query_count": len(enriched["queries"]),
        "query_tasks_added": added_query_tasks,
        "unknowns": enriched["unknowns"],
        "output_sha256": hashlib.sha256(
            json.dumps(enriched, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }
    # Recalcula a cobertura das dimensões com base nas tarefas efetivamente anexadas.
    query_ids = {item["id"]: [] for item in market["research_dimensions"]}
    for item in result["queries"]:
        if item["dimension_id"] in query_ids:
            query_ids[item["dimension_id"]].append(item["query_id"])
    uncovered = []
    for dimension in market["research_dimensions"]:
        dimension["query_ids"] = query_ids[dimension["id"]]
        if dimension["query_ids"]:
            dimension["coverage_status"] = "partial_technical_signal_only"
        else:
            uncovered.append(dimension["id"])
    market["execution_readiness"].update({
        "query_count": len(result["queries"]),
        "dimensions_with_query_tasks": sum(1 for item in market["research_dimensions"] if item["query_ids"]),
        "uncovered_dimensions": uncovered,
    })
    # O texto do modelo não é promovido a descoberta. O status de segmentos reais
    # permanece sem confirmação até coleta e análise de evidências.
    from intel.planner.research import validate_market_research_plan
    validate_market_research_plan(market)
    from intel.planner.core import _canonical_json
    result["plan_hash"] = hashlib.sha256(
        _canonical_json({key: value for key, value in result.items() if key != "plan_hash"}).encode("utf-8")
    ).hexdigest()
    return result


def enrich_plan(conn, plan: dict, *, investigation_id=None, environ=None, now=None) -> dict:
    """Enriquece um plano determinístico; uma chamada Groq, sem buscar fontes."""
    if not isinstance(plan, dict) or not isinstance(plan.get("market_research_plan"), dict):
        raise SemanticPlannerError("O plano determinístico não contém market_research_plan.")
    if plan.get("semantic_enrichment"):
        raise SemanticPlannerError("Este plano já contém enriquecimento semântico.")
    generated, metadata, query_capacity = _call_model(
        conn, plan, investigation_id=investigation_id, environ=environ, now=now,
    )
    metadata["query_capacity"] = query_capacity
    public_metadata = {key: value for key, value in metadata.items() if key != "query_capacity"}
    try:
        return _apply_enrichment(plan, generated, {**public_metadata, "query_capacity": query_capacity})
    except SemanticPlannerError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise SemanticPlannerError(f"Não foi possível integrar a resposta semântica: {exc}") from exc

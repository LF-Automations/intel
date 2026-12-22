"""Contrato estruturado de pesquisa de oportunidades tecnológicas.

Esta camada transforma o briefing e o plano de consultas existente em um
contrato mais amplo, consumível por futuras etapas de coleta, pesquisa
adaptativa, síntese e relatório. A versão atual é determinística: hipóteses e
papéis são roteiros de investigação, nunca fatos sobre o mercado.
"""

from __future__ import annotations

from copy import deepcopy


RESEARCH_PLAN_SCHEMA = "intel.market_research_plan"
RESEARCH_PLAN_VERSION = "1.0"

# IDs estáveis: relatórios, resultados e futuras etapas adaptativas poderão
# referenciar dimensões sem depender do texto traduzido dos títulos.
DIMENSIONS = (
    {
        "id": "market_context",
        "title": "Contexto e estrutura do mercado",
        "question": "Como o mercado relacionado ao tema está organizado e quais são seus limites?",
        "targets": ["categorias", "cadeia de valor", "modelo de entrega", "geografia", "tendências"],
        "source_families": ["industry_reports", "public_statistics", "official_vendor_sites"],
    },
    {
        "id": "segments_and_buyers",
        "title": "Segmentos, usuários e compradores",
        "question": "Quais tipos de organização e papéis usam, influenciam, compram ou pagam por soluções?",
        "targets": ["segmentos", "usuários", "compradores", "decisores", "influenciadores", "pagadores"],
        "source_families": ["customer_cases", "user_communities", "industry_associations", "procurement_data"],
    },
    {
        "id": "workflows_and_processes",
        "title": "Processos e fluxos de trabalho",
        "question": "Quais atividades, entradas, etapas, decisões, saídas e ferramentas compõem os processos?",
        "targets": ["etapas", "tarefas", "transferências", "sistemas", "planilhas", "trabalho manual"],
        "source_families": ["technical_communities", "software_issue_trackers", "technical_q_and_a", "vendor_documentation"],
    },
    {
        "id": "problems_and_impacts",
        "title": "Problemas, dores e impactos",
        "question": "Quais dificuldades são relatadas, por quem, em que contexto e com quais consequências?",
        "targets": ["frequência relatada", "tempo", "custo", "erros", "atrasos", "retrabalho", "risco"],
        "source_families": ["user_reviews", "user_communities", "technical_communities", "software_issue_trackers"],
    },
    {
        "id": "technology_fit",
        "title": "Adequação a soluções de software",
        "question": "Quais partes do problema podem ser resolvidas por software, apoiadas por software ou não são primariamente tecnológicas?",
        "targets": ["automatização", "digitalização", "integração", "dados", "coordenação", "dependências físicas"],
        "source_families": ["workflow_evidence", "vendor_documentation", "technical_communities"],
    },
    {
        "id": "current_solutions",
        "title": "Soluções e alternativas atuais",
        "question": "Como o problema é resolvido hoje, incluindo produtos, serviços, planilhas, trabalho interno e improvisos?",
        "targets": ["software", "serviços", "planilhas", "desenvolvimento interno", "processos manuais", "substitutos"],
        "source_families": ["official_vendor_sites", "software_directories", "marketplaces", "user_reviews", "technical_communities", "software_issue_trackers"],
    },
    {
        "id": "competitors_and_substitutes",
        "title": "Empresas, concorrentes e substitutos",
        "question": "Quais empresas, produtos, prestadores e alternativas atendem o mesmo trabalho ou necessidade?",
        "targets": ["empresas", "produtos", "público-alvo", "posicionamento", "funcionalidades", "alternativas indiretas"],
        "source_families": ["official_vendor_sites", "software_directories", "marketplaces", "company_registries", "technical_communities"],
    },
    {
        "id": "pricing_and_business_models",
        "title": "Preços e modelos comerciais",
        "question": "Como as soluções cobram, quais modelos comerciais existem e quais preços são publicamente documentados?",
        "targets": ["preços publicados", "assinaturas", "cobrança por uso", "licenças", "serviços", "limites de planos"],
        "source_families": ["vendor_pricing_pages", "marketplaces", "procurement_data"],
    },
    {
        "id": "adoption_and_integration",
        "title": "Adoção, integração e barreiras",
        "question": "Quais obstáculos técnicos, operacionais, econômicos ou organizacionais dificultam adoção e troca de solução?",
        "targets": ["integrações", "migração", "complexidade", "segurança", "conformidade", "dependência de fornecedor"],
        "source_families": ["vendor_documentation", "software_issue_trackers", "technical_q_and_a", "job_postings", "user_reviews"],
    },
    {
        "id": "counterevidence_and_risks",
        "title": "Contraevidências, riscos e alternativas satisfatórias",
        "question": "Que informações mostram que o problema é raro, já está bem resolvido, não tem impacto ou não justifica uma nova solução?",
        "targets": ["experiências positivas", "baixa frequência", "alternativas suficientes", "barreiras", "riscos", "explicações alternativas"],
        "source_families": ["user_reviews", "customer_cases", "official_vendor_sites", "technical_communities"],
    },
)

# Estes padrões são perguntas de pesquisa reutilizáveis. Não afirmam que o
# problema exista no tema informado.
PROBLEM_PATTERNS = (
    {
        "id": "manual_repetitive_work",
        "label": "Trabalho manual ou repetitivo",
        "question": "Há tarefas recorrentes de digitação, conferência, classificação, cálculo ou transferência de informações?",
        "candidate_fit": "software_solvable_candidate",
        "fit_rationale": "Tarefas digitais repetitivas podem ser candidatas a automação, desde que volume, exceções e custo justifiquem a solução.",
    },
    {
        "id": "fragmented_information",
        "label": "Informações e ferramentas fragmentadas",
        "question": "As informações ficam espalhadas entre planilhas, mensagens, documentos ou sistemas que não se integram?",
        "candidate_fit": "software_solvable_candidate",
        "fit_rationale": "Integração, centralização e sincronização são capacidades de software; a existência e o impacto da fragmentação precisam ser comprovados.",
    },
    {
        "id": "low_visibility_and_reporting",
        "label": "Baixa visibilidade e dificuldade de acompanhamento",
        "question": "Há dificuldade para acompanhar estado, indicadores, pendências, desempenho ou exceções?",
        "candidate_fit": "software_solvable_candidate",
        "fit_rationale": "Monitoramento, registros e relatórios podem ser digitais, mas dados ausentes ou processos não padronizados podem limitar a solução.",
    },
    {
        "id": "coordination_and_communication",
        "label": "Coordenação e comunicação fragmentadas",
        "question": "Existem atrasos, repasses, agendamentos ou comunicação distribuída entre pessoas e organizações?",
        "candidate_fit": "software_supported_candidate",
        "fit_rationale": "Software pode apoiar coordenação e comunicação, mas não elimina dependências humanas ou físicas.",
    },
    {
        "id": "integration_and_interoperability",
        "label": "Integração e interoperabilidade",
        "question": "As ferramentas existentes não trocam dados adequadamente ou exigem integrações frágeis?",
        "candidate_fit": "software_solvable_candidate",
        "fit_rationale": "APIs, conectores e sincronização podem resolver partes digitais; acesso, estabilidade e autorização das plataformas precisam ser verificados.",
    },
    {
        "id": "traceability_and_control",
        "label": "Rastreabilidade, auditoria e controle",
        "question": "É difícil reconstruir quem fez o quê, quando, com quais dados e qual foi o resultado?",
        "candidate_fit": "software_supported_candidate",
        "fit_rationale": "Registros, trilhas de auditoria e controles podem apoiar rastreabilidade, sem substituir governança e procedimentos adequados.",
    },
    {
        "id": "non_software_root_causes",
        "label": "Causas não primariamente tecnológicas",
        "question": "O problema decorre principalmente de falta de recursos físicos, capacidade, infraestrutura, política ou fatores humanos?",
        "candidate_fit": "not_primarily_software_candidate",
        "fit_rationale": "Uma solução digital pode não remover a causa raiz; investigar antes de propor software.",
    },
)

ROLE_TYPES = (
    {"id": "end_user", "label": "Usuário operacional", "question": "Quem executa as tarefas no processo?"},
    {"id": "buyer", "label": "Comprador ou pagador", "question": "Quem controla orçamento e paga pela solução?"},
    {"id": "decision_maker", "label": "Decisor", "question": "Quem aprova a adoção ou troca de ferramenta?"},
    {"id": "influencer", "label": "Influenciador ou especialista", "question": "Quem especifica, recomenda, integra ou opera tecnicamente a solução?"},
    {"id": "solution_provider", "label": "Fornecedor ou prestador", "question": "Quais empresas ou profissionais já entregam solução, serviço ou substituto?"},
)

# Fontes que já possuem adaptador no snapshot da Fase 7.4.
CONNECTED_SOURCE_FAMILIES = {
    "hn_algolia": {
        "family": "technical_communities",
        "label": "Discussões públicas do Hacker News",
        "coverage": "qualitative_technical_discussion",
        "limitation": "Comunidade internacional de tecnologia; não representa compradores de um setor específico.",
    },
    "github_issues": {
        "family": "software_issue_trackers",
        "label": "Issues públicas do GitHub",
        "coverage": "software_bugs_and_feature_requests",
        "limitation": "Cobre projetos de software públicos; não representa o conjunto de empresas ou usuários do mercado.",
    },
    "stackexchange": {
        "family": "technical_q_and_a",
        "label": "Perguntas técnicas do Stack Exchange",
        "coverage": "technical_questions_and_implementation_friction",
        "limitation": "Amostra de comunidades técnicas; não mede prevalência, orçamento ou disposição a pagar.",
    },
}

NOT_CONNECTED_SOURCE_FAMILIES = (
    {"id": "official_vendor_sites", "label": "Sites oficiais e páginas de produtos", "required_for": ["current_solutions", "competitors_and_substitutes" ]},
    {"id": "software_directories", "label": "Diretórios e catálogos de software", "required_for": ["current_solutions", "competitors_and_substitutes"]},
    {"id": "user_reviews", "label": "Plataformas de avaliações e reviews", "required_for": ["problems_and_impacts", "current_solutions", "counterevidence_and_risks"]},
    {"id": "marketplaces", "label": "Marketplaces de software e serviços", "required_for": ["current_solutions", "competitors_and_substitutes", "pricing_and_business_models"]},
    {"id": "vendor_pricing_pages", "label": "Páginas públicas de preços", "required_for": ["pricing_and_business_models"]},
    {"id": "industry_reports", "label": "Relatórios e estudos setoriais", "required_for": ["market_context"]},
    {"id": "public_statistics", "label": "Estatísticas e bases públicas", "required_for": ["market_context", "segments_and_buyers"]},
    {"id": "job_postings", "label": "Vagas e descrições de trabalho", "required_for": ["adoption_and_integration", "segments_and_buyers"]},
    {"id": "company_registries", "label": "Cadastros e diretórios empresariais", "required_for": ["competitors_and_substitutes", "market_context"]},
    {"id": "customer_cases", "label": "Cases e depoimentos de clientes", "required_for": ["segments_and_buyers", "counterevidence_and_risks"]},
    {"id": "industry_associations", "label": "Associações e entidades setoriais", "required_for": ["segments_and_buyers", "market_context"]},
    {"id": "procurement_data", "label": "Compras públicas e dados de contratação", "required_for": ["segments_and_buyers", "pricing_and_business_models"]},
    {"id": "vendor_documentation", "label": "Documentação oficial e referências de API", "required_for": ["workflows_and_processes", "technology_fit", "adoption_and_integration"]},
)

DIMENSION_BY_ID = {item["id"]: item for item in DIMENSIONS}

# Templates para consultas exploratórias de temas que ainda não têm perfil
# curado. Os sufixos não são traduções do tema, apenas focos de busca genéricos.
GENERIC_QUERY_FOCI = {
    "pt": (
        ("problems_and_impacts", "problemas dificuldades", "problem_discovery", "broad"),
        ("workflows_and_processes", "processo manual", "workflow_discovery", "broad"),
        ("current_solutions", "software ferramentas", "solution_discovery", "broad"),
        ("competitors_and_substitutes", "alternativas produtos", "competitor_discovery", "broad"),
        ("adoption_and_integration", "integracao API", "integration_discovery", "deep"),
        ("counterevidence_and_risks", "funciona bem", "counterevidence_discovery", "deep"),
    ),
    "en": (
        ("problems_and_impacts", "problems difficulties", "problem_discovery", "broad"),
        ("workflows_and_processes", "manual workflow", "workflow_discovery", "broad"),
        ("current_solutions", "software tools", "solution_discovery", "broad"),
        ("competitors_and_substitutes", "alternatives products", "competitor_discovery", "broad"),
        ("adoption_and_integration", "integration API", "integration_discovery", "deep"),
        ("counterevidence_and_risks", "works well", "counterevidence_discovery", "deep"),
    ),
}


def _unique_strings(values) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    return list(dict.fromkeys(value for value in values if isinstance(value, str) and value.strip()))


def build_market_research_plan(
    *,
    topic: str,
    language: str,
    decomposition: dict,
    providers: list[str],
    queries: list[dict],
) -> dict:
    """Cria o contrato da pesquisa; não transforma padrões em afirmações factuais."""
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("topic precisa ser um texto não vazio.")
    if language not in {"pt", "en"}:
        raise ValueError("language precisa ser pt ou en.")
    if not isinstance(decomposition, dict):
        raise ValueError("decomposition precisa ser um objeto.")
    if not isinstance(providers, list) or not all(provider in CONNECTED_SOURCE_FAMILIES for provider in providers):
        raise ValueError("providers contém fonte sem adaptador de pesquisa.")
    if not isinstance(queries, list):
        raise ValueError("queries precisa ser uma lista.")

    query_ids_by_dimension: dict[str, list[str]] = {item["id"]: [] for item in DIMENSIONS}
    for item in queries:
        if not isinstance(item, dict):
            continue
        dimension_id = item.get("dimension_id")
        query_id = item.get("query_id")
        if dimension_id in query_ids_by_dimension and isinstance(query_id, str):
            query_ids_by_dimension[dimension_id].append(query_id)

    selected_families = {
        CONNECTED_SOURCE_FAMILIES[provider]["family"] for provider in providers
    }
    dimension_plans = []
    uncovered_dimensions = []
    for source in DIMENSIONS:
        supported = [family for family in source["source_families"] if family in selected_families]
        missing = [family for family in source["source_families"] if family not in selected_families]
        linked_queries = query_ids_by_dimension[source["id"]]
        if linked_queries:
            coverage_status = "partial_technical_signal_only"
        elif supported:
            coverage_status = "source_available_but_no_query_planned"
        else:
            coverage_status = "not_covered_by_current_connectors"
        if coverage_status != "partial_technical_signal_only":
            uncovered_dimensions.append(source["id"])
        dimension_plans.append({
            **deepcopy(source),
            "query_ids": linked_queries,
            "connected_source_families": supported,
            "missing_source_families": missing,
            "coverage_status": coverage_status,
        })

    pattern_hypotheses = []
    for pattern in PROBLEM_PATTERNS:
        pattern_hypotheses.append({
            **deepcopy(pattern),
            "statement": f"Investigar se o contexto '{topic}' apresenta este tipo de dificuldade.",
            "evidence_status": "unverified_hypothesis",
            "not_a_finding": True,
        })

    actual_segments_status = "not_identified_at_planning_stage; source evidence and/or semantic enrichment required"
    planning_method = decomposition.get("method", "unknown")
    semantic_enrichment_needed = decomposition.get("profile_id") == "unmapped_topic"

    source_inventory = []
    for provider in providers:
        profile = CONNECTED_SOURCE_FAMILIES[provider]
        source_inventory.append({
            "provider": provider,
            **deepcopy(profile),
            "status": "connected",
        })
    for family in NOT_CONNECTED_SOURCE_FAMILIES:
        source_inventory.append({
            "provider": None,
            "family": family["id"],
            "label": family["label"],
            "coverage": "not_available_in_current_planner",
            "required_for": list(family["required_for"]),
            "status": "not_connected",
            "limitation": "Dimensão não pode ser considerada pesquisada até existir coletor e execução rastreável.",
        })

    plan = {
        "schema": RESEARCH_PLAN_SCHEMA,
        "schema_version": RESEARCH_PLAN_VERSION,
        "objective": "discover_software_and_technology_opportunities",
        "input": {
            "topic": topic,
            "language": language,
            "language_detection": "heuristic_from_input_text",
            "geography": None,
            "geography_status": "not_provided; do not infer from language",
        },
        "planning": {
            "method": "deterministic_research_contract_v1",
            "decomposition_method": planning_method,
            "decomposition_profile": decomposition.get("profile_id", "unknown"),
            "semantic_enrichment": "not_used",
            "semantic_enrichment_required": semantic_enrichment_needed,
            "interpretation_status": "curated_hypothesis_profile" if not semantic_enrichment_needed else "generic_template_only",
            "confidence": "limited_without_semantic_enrichment_and_market_sources",
            "assumptions": [],
            "prohibited_inferences": [
                "Não inferir país, tamanho do mercado, comprador ou disposição a pagar a partir do idioma.",
                "Não transformar padrões genéricos de problema em descobertas factuais.",
                "Não tratar contagem de documentos, issues ou comentários como prevalência de mercado.",
            ],
        },
        "market_discovery": {
            "actual_segments": [],
            "actual_segments_status": actual_segments_status,
            "actor_roles_to_identify": deepcopy(list(ROLE_TYPES)),
            "segment_discovery_questions": [
                "Quais tipos de organização enfrentam o processo relacionado ao tema?",
                "Quem executa o trabalho e quem sofre as consequências?",
                "Quem escolhe, aprova e paga por uma solução?",
                "Quais diferenças de porte, maturidade e contexto alteram a necessidade?",
            ],
            "workflow_archetypes_to_investigate": [
                "recebimento de informações, documentos ou solicitações",
                "registro, digitação, classificação ou transformação de dados",
                "aprovação, decisão, cálculo ou conciliação",
                "coordenação, comunicação, agendamento ou transferência entre atores",
                "execução, acompanhamento, monitoramento e tratamento de exceções",
                "armazenamento, prestação de contas, auditoria e geração de relatórios",
            ],
        },
        "problem_hypotheses": pattern_hypotheses,
        "technology_fit_framework": {
            "status": "candidate_patterns_only_not_assessed_for_this_topic",
            "classes": [
                {
                    "id": "software_solvable",
                    "description": "A causa e o resultado são predominantemente digitais ou informacionais; automação, dados, workflow ou integração podem resolver a parte central.",
                },
                {
                    "id": "software_supported",
                    "description": "Software melhora coordenação, rastreabilidade ou decisão, mas a execução depende de pessoas, equipamentos ou operações físicas.",
                },
                {
                    "id": "not_primarily_software",
                    "description": "A causa principal é física, material, regulatória, política ou humana e não pode ser removida apenas com software.",
                },
            ],
            "assessment_rule": "Classificar cada problema somente após identificar causa, processo, ator afetado e evidências; manter status não avaliado quando faltar informação.",
        },
        "research_dimensions": dimension_plans,
        "entity_discovery": {
            "entities_to_identify": ["organizations", "products", "buyers", "users", "direct_competitors", "indirect_competitors", "substitutes", "service_providers"],
            "facts_to_capture": ["official_name", "website", "product_name", "target_segment", "use_case", "features", "integrations", "published_pricing", "business_model", "source_document_ids", "evidence_ids"],
            "identity_rule": "Não promover nome de página ou diretório a empresa/produto confirmado sem verificação de identidade e fonte apropriada.",
        },
        "source_strategy": {
            "connected_sources": source_inventory[:len(providers)],
            "not_connected_source_families": source_inventory[len(providers):],
            "coverage_warning": "As fontes atualmente conectadas são comunidades técnicas; não constituem uma amostra de compradores nem cobrem sozinhas o mercado comercial.",
        },
        "adaptive_research_rules": [
            {
                "trigger": "consulta sem resultados ou com poucos documentos",
                "action": "Tentar sinônimos, formulação alternativa, outro idioma somente quando houver tradução confiável e outra família de fontes; ausência de resultados não prova ausência do problema.",
            },
            {
                "trigger": "nome de empresa ou produto aparece em documento",
                "action": "Verificar identidade, domínio oficial, público-alvo, produto, funcionalidades, integrações e preços publicados em fontes próprias.",
            },
            {
                "trigger": "reclamação ou limitação é encontrada",
                "action": "Procurar relatos independentes, respostas do fornecedor, alternativas e experiências positivas que possam contradizer a hipótese.",
            },
            {
                "trigger": "nenhum concorrente direto é encontrado",
                "action": "Pesquisar substitutos indiretos, planilhas, serviços, desenvolvimento interno, processos manuais e fornecedores adjacentes antes de concluir que não há concorrência.",
            },
            {
                "trigger": "preço ou modelo comercial não aparece em fonte confiável",
                "action": "Registrar como não documentado; não estimar nem inferir preço a partir de categoria ou concorrente semelhante.",
            },
            {
                "trigger": "fontes divergem ou contradizem hipótese",
                "action": "Preservar ambas as evidências, verificar contexto/data/independência e atualizar a hipótese sem apagar a contraevidência.",
            },
        ],
        "report_requirements": [
            "Resumo executivo e escopo da pesquisa.",
            "Mercado, segmentos, atores e fluxos de trabalho identificados.",
            "Problemas e impactos com evidências e contexto.",
            "Adequação tecnológica de cada problema e suas dependências.",
            "Soluções atuais, concorrentes diretos/indiretos e substitutos.",
            "Comparação de funcionalidades, integrações, preços e modelos apenas quando documentados.",
            "Oportunidades candidatas, contraevidências, barreiras e riscos.",
            "Metodologia, cobertura de fontes, datas, limitações, desconhecidos e recomendações.",
        ],
        "execution_readiness": {
            "status": "partial_source_coverage",
            "query_count": len(queries),
            "dimension_count": len(dimension_plans),
            "dimensions_with_query_tasks": sum(1 for item in dimension_plans if item["query_ids"]),
            "uncovered_dimensions": uncovered_dimensions,
            "requires_additional_source_connectors": True,
            "semantic_enrichment_required": semantic_enrichment_needed,
        },
        "limitations": [
            "Este contrato organiza a pesquisa, mas ainda não identifica segmentos específicos para temas não reconhecidos semanticamente.",
            "As hipóteses genéricas são roteiro de investigação, não afirmações de que os problemas existam.",
            "As consultas executáveis atuais cobrem principalmente comunidades técnicas e issues de software.",
            "Sites oficiais, diretórios, avaliações, marketplaces, preços e dados setoriais ainda exigem coletores dedicados.",
            "O plano não estima TAM/SAM/SOM, prevalência, demanda pagante ou disposição a pagar.",
        ],
    }
    validate_market_research_plan(plan)
    return plan


def validate_market_research_plan(plan: dict) -> None:
    """Valida a estrutura comum para plano determinístico ou futuro plano LLM."""
    if not isinstance(plan, dict):
        raise ValueError("market_research_plan precisa ser um objeto.")
    if plan.get("schema") != RESEARCH_PLAN_SCHEMA:
        raise ValueError("schema de market_research_plan inválido.")
    if plan.get("schema_version") != RESEARCH_PLAN_VERSION:
        raise ValueError("schema_version de market_research_plan não suportada.")
    required_sections = {
        "input", "planning", "market_discovery", "problem_hypotheses",
        "technology_fit_framework", "research_dimensions", "entity_discovery",
        "source_strategy", "adaptive_research_rules", "report_requirements",
        "execution_readiness", "limitations",
    }
    if not required_sections.issubset(plan):
        missing = sorted(required_sections - set(plan))
        raise ValueError("Seções ausentes em market_research_plan: " + ", ".join(missing))
    topic = plan["input"].get("topic") if isinstance(plan["input"], dict) else None
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("market_research_plan.input.topic precisa ser texto não vazio.")
    dimensions = plan.get("research_dimensions")
    if not isinstance(dimensions, list) or len(dimensions) != len(DIMENSIONS):
        raise ValueError(f"research_dimensions precisa conter exatamente {len(DIMENSIONS)} dimensões.")
    dimension_ids = [item.get("id") if isinstance(item, dict) else None for item in dimensions]
    expected_ids = [item["id"] for item in DIMENSIONS]
    if dimension_ids != expected_ids:
        raise ValueError("research_dimensions contém IDs ausentes, duplicados ou fora da ordem canônica.")
    if not isinstance(plan.get("problem_hypotheses"), list) or not plan["problem_hypotheses"]:
        raise ValueError("problem_hypotheses precisa conter ao menos uma hipótese de pesquisa.")
    if not isinstance(plan.get("adaptive_research_rules"), list) or not plan["adaptive_research_rules"]:
        raise ValueError("adaptive_research_rules precisa conter regras.")
    for hypothesis in plan["problem_hypotheses"]:
        if not isinstance(hypothesis, dict) or hypothesis.get("evidence_status") != "unverified_hypothesis":
            raise ValueError("Hipóteses precisam estar explicitamente marcadas como não verificadas.")
        if hypothesis.get("not_a_finding") is not True:
            raise ValueError("Hipóteses não podem ser apresentadas como descobertas.")


def research_benchmark_cases() -> list[dict]:
    """Carrega temas variados para testar o contrato sem chamadas externas."""
    import json
    from pathlib import Path

    path = Path(__file__).with_name("research_quality_cases.json")
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, list) or not payload:
        raise ValueError("Os casos do benchmark de pesquisa precisam formar uma lista não vazia.")
    seen = set()
    for index, case in enumerate(payload, start=1):
        if not isinstance(case, dict) or not {"id", "brief", "language"}.issubset(case):
            raise ValueError(f"Caso de pesquisa {index} não contém id, brief e language.")
        if (not isinstance(case["id"], str) or not case["id"].strip()
                or case["id"] in seen):
            raise ValueError(f"ID inválido ou duplicado no caso de pesquisa {index}.")
        if not isinstance(case["brief"], str) or not case["brief"].strip():
            raise ValueError(f"Briefing vazio no caso de pesquisa {case['id']}.")
        if case["language"] not in {"pt", "en"}:
            raise ValueError(f"Idioma inválido no caso de pesquisa {case['id']}.")
        seen.add(case["id"])
    return payload

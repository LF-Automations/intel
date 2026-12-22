"""Comandos de prévia do planejador."""

import contextlib
import json
import sys

from intel import investigations
from intel.planner import PlannerError, build_plan
from intel.planner.quality import run_benchmark
from intel.planner.core import DEFAULT_SOURCES
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _clean(value: str) -> str:
    return sanitize_terminal(value or "")


def cmd_preview(args) -> int:
    inv_info = None
    since = args.since
    until = args.until
    date_mode = args.date_mode
    investigation_id = None

    if args.investigation:
        with contextlib.closing(abrir_banco()) as conn:
            inv = investigations.obter(conn, args.investigation)
            if inv is None:
                print(
                    f"Investigação não encontrada: {_clean(args.investigation)}",
                    file=sys.stderr,
                )
                return 1
            inv_info = {"id": inv["id"], "name": inv["name"]}
            investigation_id = inv["id"]
            since = since if since is not None else inv["since_date"]
            until = until if until is not None else inv["until_date"]
            date_mode = date_mode or inv["date_mode"]

    try:
        plan = build_plan(
            args.brief,
            since=since,
            until=until,
            date_mode=date_mode or "strict",
            results_per_query=args.limit,
            investigation_id=investigation_id,
            sources=args.sources,
        )
    except PlannerError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if inv_info:
        plan["investigation"] = inv_info

    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=False))
        return 0

    temporal = plan["temporal_filter"]
    print("PRÉVIA DO PLANO DE PESQUISA")
    print("Nenhuma requisição externa foi executada; nenhuma cota foi consumida.")
    if inv_info:
        print(f"Investigação: #{inv_info['id']} — {_clean(inv_info['name'])}")
    print(f"Briefing: {_clean(plan['brief'])}")
    print(f"Fontes previstas: {', '.join(plan.get('providers', [plan['provider']]))}")
    print(
        f"Período: {temporal['since'] or 'sem início'} até "
        f"{temporal['until'] or 'sem fim'} | modo: {temporal['date_mode']}"
    )
    strategy = plan["query_strategy"]
    print(
        f"Consultas planejadas: {plan['query_count']} | amplas: {strategy['broad_queries']} "
        f"| aprofundamento: {strategy['deep_queries']} | resultados por consulta: {args.limit}"
    )
    decomposition = plan["decomposition"]
    print(
        f"Decomposição: {decomposition['profile_label']} "
        f"({decomposition['method']}; {decomposition['confidence_label']})"
    )
    for cluster in plan["problem_clusters"]:
        print(f"- Problema pesquisável: {_clean(cluster['name'])} — {_clean(cluster['description'])}")
    research_plan = plan["market_research_plan"]
    readiness = research_plan["execution_readiness"]
    print(
        f"Contrato de pesquisa: {research_plan['schema']} v{research_plan['schema_version']} "
        f"| dimensões: {readiness['dimensions_with_query_tasks']}/{readiness['dimension_count']} com consultas"
    )
    print(
        f"Interpretação: {research_plan['planning']['interpretation_status']} "
        f"| enriquecimento semântico necessário: "
        f"{'sim' if research_plan['planning']['semantic_enrichment_required'] else 'não'}"
    )
    print("Segmentos reais identificados: nenhum nesta etapa; papéis-alvo serão investigados nas fontes.")
    print("Hipóteses de problema: " + str(len(research_plan["problem_hypotheses"])) + " padrões não verificados.")
    if readiness["uncovered_dimensions"]:
        print("Dimensões sem cobertura executável suficiente: " + ", ".join(readiness["uncovered_dimensions"]))
    connected = [item["label"] for item in research_plan["source_strategy"]["connected_sources"]]
    print("Fontes conectadas: " + (", ".join(connected) if connected else "nenhuma"))
    print("Atenção: fontes conectadas atualmente são comunidades técnicas; não representam compradores.")
    review = plan["quality_review"]
    print(f"Revisão estrutural: {review['status']} | consultas únicas: "
          f"{review['unique_query_count']}/{review['query_count']}")
    for check in review["checks"]:
        print(f"  [{check['status']}] {check['id']}: {_clean(check['detail'])}")
    print(f"Hash do plano: {plan['plan_hash']}")
    for item in plan["queries"]:
        print(f"\n{item['query_id']}. [{item['stage']}/{item['language']}] {item['provider']} — {item['facet']} [{item['tags']}]")
        if item.get("source_options"):
            print(f"   Opções da fonte: {_clean(json.dumps(item['source_options'], ensure_ascii=False))}")
        print(f"   Pergunta: {_clean(item['question'])}")
        print(f"   Objetivo: {_clean(item['purpose'])}")
        print(f"   Problema: {_clean(item.get('problem_cluster_id', 'não classificado'))}")
        print(f"   Adequação da fonte: {_clean(item.get('source_fit', 'não avaliada'))}")
        print(f"   Consulta: {_clean(item['query'])}")
        if item["scope_truncated"]:
            print("   Observação: o briefing foi abreviado para respeitar o limite de consulta do provedor.")
    print("\nLimitações:")
    for limitation in plan["limitations"]:
        print(f"- {_clean(limitation)}")
    print("\nRevise as consultas antes de autorizar e executar pesquisas externas.")
    return 0


def cmd_benchmark(args) -> int:
    result = run_benchmark()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "passed" else 1
    summary = result["summary"]
    print("BENCHMARK OFFLINE DO PLANEJADOR")
    print(result["interpretation"])
    print(f"Casos aprovados: {summary['passed']}/{summary['total']} | falhas: {summary['failed']}")
    for case in result["cases"]:
        state = "PASSOU" if case["passed"] else "FALHOU"
        if case.get("category") == "generic_topic_research_contract":
            print(
                f"[{state}] {case['id']} | contrato={case.get('research_contract_valid')} "
                f"dimensões={case.get('all_dimensions_present_in_canonical_order')} "
                f"| consultas={case['query_count']}"
            )
            if not case["passed"]:
                failed = [key for key, value in case.items()
                          if key not in {"id", "category", "passed"} and value is False]
                print("  Verificações: " + ", ".join(failed))
        else:
            print(
                f"[{state}] {case['id']} | clusters precisão={case['cluster_precision']:.3f} "
                f"recall={case['cluster_recall']:.3f} | consultas={case['query_count']}"
            )
            if not case["passed"]:
                print(f"  Esperado: {', '.join(case['expected_clusters'])}")
                print(f"  Obtido:   {', '.join(case['actual_clusters'])}")
    return 0 if result["status"] == "passed" else 1


def register(sub) -> None:
    plan = sub.add_parser("plan", help="planejar pesquisas sem executar chamadas externas")
    actions = plan.add_subparsers(dest="acao", metavar="ação", required=True)
    benchmark = actions.add_parser("benchmark", help="executa casos offline de regressão da qualidade do planejador")
    benchmark.add_argument("--json", action="store_true", help="imprime os resultados em JSON")
    benchmark.set_defaults(func=cmd_benchmark)
    preview = actions.add_parser("preview", help="gera uma prévia determinística do plano")
    preview.add_argument("brief", help="mercado, setor, nicho ou problema a investigar")
    preview.add_argument("--investigation", metavar="id|nome",
                         help="herda o período temporal de uma investigação existente")
    preview.add_argument("--since", help="data inicial inclusiva (YYYY-MM-DD); substitui a investigação")
    preview.add_argument("--until", help="data final inclusiva (YYYY-MM-DD); substitui a investigação")
    preview.add_argument("--date-mode", choices=("strict", "priority"),
                         help="modo temporal; por padrão herda da investigação ou usa strict")
    preview.add_argument("--limit", type=int, default=20,
                         help="resultados por consulta planejada (1 a 50; padrão 20)")
    preview.add_argument(
        "--sources", default=",".join(DEFAULT_SOURCES),
        help="fontes separadas por vírgula (hn_algolia,github_issues,stackexchange); padrão: todas",
    )
    preview.add_argument("--json", action="store_true", help="imprime o plano como JSON")
    preview.set_defaults(func=cmd_preview)

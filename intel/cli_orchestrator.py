"""CLI para criar, inspecionar e recuperar execuções persistentes."""

import contextlib
import json
import os
import sys

from intel import investigations, governance
from intel.collector.hn import collect_task
from intel.collector.registry import build_handlers
from intel.orchestrator import (
    OrchestratorError, create_run, execute_run, get_run, list_tasks,
    resume_run, run_summary,
)
from intel.planner.core import DEFAULT_SOURCES, PlannerError, build_plan
from intel.planner.semantic import SemanticPlannerError, enrich_plan
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _safe(value, limit=180):
    text = " ".join(sanitize_terminal(str(value or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cmd_create(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        inv = investigations.obter(conn, args.investigation)
        if inv is None:
            print(f"Investigação não encontrada: {args.investigation}", file=sys.stderr)
            return 1
        brief = args.brief or inv["description"] or inv["name"]
        try:
            plan = build_plan(
                brief,
                since=inv["since_date"],
                until=inv["until_date"],
                date_mode=inv["date_mode"],
                results_per_query=args.limit,
                investigation_id=inv["id"],
                sources=args.sources,
            )
            semantic_metadata = None
            if args.semantic:
                if not governance.is_enabled(conn, "groq_llm"):
                    print(
                        "O provedor groq_llm não está autorizado. Revise os dados enviados e autorize com: "
                        "python -m intel provider enable groq_llm",
                        file=sys.stderr,
                    )
                    return 1
                if not os.environ.get("GROQ_API_KEY", "").strip():
                    print("Defina GROQ_API_KEY no ambiente antes de usar --semantic.", file=sys.stderr)
                    return 1
                print("ENRIQUECIMENTO SEMÂNTICO — chamada externa à Groq")
                print("Modelo: openai/gpt-oss-20b | provedor: groq_llm")
                print("Dados enviados: tema e metadados resumidos deste plano (dimensões, clusters conhecidos e provedores selecionados).")
                print("Não serão enviados: documentos coletados, evidências, banco de dados, arquivos locais ou dados de clientes.")
                print("A chamada consome 1 unidade da cota local, mesmo se a API falhar após o envio.")
                print("CUSTO: só prossiga se sua conta Groq estiver no plano Free.")
                print("O programa não consegue verificar seu plano nem impedir cobranças em uma conta Developer/paga.")
                print("A cota local não é um limite financeiro; não faça upgrade para Developer.")
                print("Não inclua informações confidenciais no tema.")
                try:
                    answer = input("Digite ENRIQUECER GRATUITO para autorizar uma chamada à API Groq: ").strip()
                except EOFError:
                    answer = ""
                if answer != "ENRIQUECER GRATUITO":
                    print("Enriquecimento cancelado. Nenhuma chamada foi feita e nenhuma cota foi consumida.")
                    return 1
                plan = enrich_plan(conn, plan, investigation_id=inv["id"])
                semantic_metadata = plan.get("semantic_enrichment", {})
            run_id = create_run(conn, inv["id"], plan)
        except (PlannerError, OrchestratorError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except SemanticPlannerError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        tasks = list_tasks(conn, run_id)
        run = get_run(conn, run_id)
    print(f"Execução de pesquisa: #{run_id}")
    print(f"Investigação: #{inv['id']} — {_safe(inv['name'])}")
    print(f"Briefing: {_safe(brief, 240)}")
    print(f"Plano: {run['plan_hash']}")
    print(f"Fontes: {', '.join(plan.get('providers', [plan.get('provider', 'desconhecido')]))}")
    print(f"Tarefas persistidas: {len(tasks)} | estado: {run['status']}")
    if semantic_metadata:
        print(
            "Enriquecimento semântico: concluído | "
            f"modelo: {semantic_metadata.get('model', 'desconhecido')} | "
            f"segmentos candidatos: {semantic_metadata.get('candidate_segment_count', 0)} | "
            f"problemas hipotéticos: {semantic_metadata.get('problem_hypothesis_count', 0)} | "
            f"consultas semânticas propostas: {semantic_metadata.get('query_count', 0)} | tarefas novas: {semantic_metadata.get('query_tasks_added', 0)}"
        )
        print("A chamada Groq foi executada; nenhuma pesquisa nas fontes de mercado foi executada nesta etapa.")
    else:
        print("Nenhuma requisição externa foi executada; nenhuma cota foi consumida.")
    print(f"Consulte: python -m intel orchestrator status {run_id}")
    return 0


def cmd_status(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            summary = run_summary(conn, args.run_id)
        except OrchestratorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    run = summary["run"]
    counts = summary["counts"]
    print(f"Execução #{run['id']} — {_safe(run['investigation_name'])}")
    print(f"Estado: {run['status']}")
    print(f"Plano: {run['plan_hash']}")
    print(f"Criada: {run['created_at']} | Atualizada: {run['updated_at']}")
    print("Tarefas: " + " | ".join(f"{name}: {counts[name]}" for name in counts))
    if run["last_error"]:
        print(f"Último erro: {_safe(run['last_error'], 500)}")
    return 0


def cmd_tasks(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        run = get_run(conn, args.run_id)
        if run is None:
            print(f"Execução não encontrada: #{args.run_id}", file=sys.stderr)
            return 1
        tasks = list_tasks(conn, args.run_id)
    print(f"Tarefas da execução #{args.run_id}:")
    for task in tasks:
        print(f"{task['sequence']:02d}. [{task['status']:<9}] {task['facet_id']} — {_safe(task['query'], 200)}")
        try:
            payload = json.loads(task["payload_json"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        if payload.get("stage"):
            print(f"    etapa: {payload.get('stage')} | idioma: {payload.get('language', 'und')}")
        if task["attempts"]:
            print(f"    tentativas: {task['attempts']}/{task['max_attempts']}")
        if task["last_error"]:
            print(f"    observação: {_safe(task['last_error'], 300)}")
        if task["result_json"]:
            try:
                result = json.loads(task["result_json"])
            except (TypeError, ValueError):
                result = {}
            if result.get("search_run_id"):
                print(
                    f"    busca #{result['search_run_id']} | "
                    f"hits salvos: {result.get('saved_hits', 0)}/{result.get('total_hits', 0)} | "
                    f"documentos únicos nesta busca: {result.get('unique_documents', 0)}"
                )
                metrics = result.get("metrics", {})
                result_quality = result.get("result_quality", {})
                if result_quality:
                    warnings = ",".join(result_quality.get("warnings", [])) or "none"
                    print(
                        f"    triagem heurística: {result_quality.get('status', 'unknown')} | "
                        f"bots={result_quality.get('automated_author_count', 0)} | "
                        f"títulos repetidos={result_quality.get('repeated_title_items', 0)} | "
                        f"baixa sobreposição={result_quality.get('low_query_overlap_count', 0)} | "
                        f"sinais={warnings}"
                    )
                if metrics:
                    print(
                        "    métricas: API={api_total_hits} | recebidos={raw_items_received} | "
                        "válidos={valid_items} | inválidos={invalid_items} | "
                        "duplicados na página={duplicates_in_page} | descartados por data={temporal_drops} | "
                        "novos={new_documents} | já conhecidos={already_known_documents} | "
                        "ocupação da página={page_fill_rate_pct}%".format(**{
                            key: metrics.get(key, 0) for key in (
                                "api_total_hits", "raw_items_received", "valid_items", "invalid_items",
                                "duplicates_in_page", "temporal_drops", "new_documents",
                                "already_known_documents", "page_fill_rate_pct",
                            )
                        })
                    )
                    if metrics.get("api_total_hits", 0) == 0:
                        print("    leitura: esta consulta não encontrou resultados; isso não prova ausência do problema.")
    return 0



def cmd_execute(args) -> int:
    """Mostra o payload externo e executa tarefas dos provedores após confirmação."""
    with contextlib.closing(abrir_banco()) as conn:
        run = get_run(conn, args.run_id)
        if run is None:
            print(f"Execução não encontrada: #{args.run_id}", file=sys.stderr)
            return 1
        if run["status"] not in ("pending", "running"):
            print(
                f"A execução está {run['status']}. Use 'orchestrator resume' "
                "e revise tarefas running/failed antes de executar.",
                file=sys.stderr,
            )
            return 1
        tasks = list_tasks(conn, args.run_id)
        active = [t for t in tasks if t["status"] == "running"]
        failed = [t for t in tasks if t["status"] == "failed"]
        if active:
            print(
                "Há tarefa(s) running de uma execução anterior. Revise e use "
                "'orchestrator resume --retry-running' somente se aceitar possível repetição.",
                file=sys.stderr,
            )
            return 1
        if failed:
            print("Há tarefas failed. Use 'orchestrator resume --retry-failed' após revisar.", file=sys.stderr)
            return 1
        pending = [t for t in tasks if t["status"] == "pending"]
        if not pending:
            print("Não há tarefas pendentes nesta execução.")
            return 0
        # Execução por etapa: descoberta ampla primeiro, aprofundamento depois.
        # --max-tasks limita o lote dentro da etapa, sem misturar etapas.
        try:
            first_payload = json.loads(pending[0]["payload_json"] or "{}")
        except (TypeError, ValueError):
            first_payload = {}
        active_stage = first_payload.get("stage", "deep")
        stage_pending = []
        for task in pending:
            try:
                payload = json.loads(task["payload_json"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            if payload.get("stage", "deep") == active_stage:
                stage_pending.append(task)
        pending = stage_pending
        if args.max_tasks is not None:
            if args.max_tasks < 1:
                print("--max-tasks precisa ser positivo.", file=sys.stderr)
                return 1
            pending = pending[:args.max_tasks]

        # Toda consulta será enviada ao provedor durante a execução. Verifique
        # autorização e cooldown de todas as fontes antes de reivindicar tarefas.
        providers = sorted({task["provider"] for task in pending})
        unauthorized = [p for p in providers if not governance.is_enabled(conn, p)]
        if unauthorized:
            print("Provedor(es) sem autorização: " + ", ".join(unauthorized), file=sys.stderr)
            for provider in unauthorized:
                print(f"Autorize com: python -m intel provider enable {provider}", file=sys.stderr)
            return 1

        cooling = []
        for provider in providers:
            remaining_seconds = governance.cooldown_remaining(conn, provider)
            if remaining_seconds:
                info = governance.cooldown_info(conn, provider)
                reason = f" ({info['reason']})" if info and info["reason"] else ""
                cooling.append((provider, remaining_seconds, reason))
        if cooling:
            print("Execução adiada: um ou mais provedores exigem backoff.", file=sys.stderr)
            for provider, seconds, reason in cooling:
                print(f"{provider}: aguarde aproximadamente {seconds} segundo(s){reason}.", file=sys.stderr)
            print("Nenhuma tarefa foi reivindicada e nenhuma cota foi consumida nesta tentativa.", file=sys.stderr)
            return 1

        # Aplica cota de cada provedor separadamente; não compara o total de
        # tarefas da etapa com a cota de uma fonte diferente.
        remaining_capacity = {}
        for provider in providers:
            limits = governance.usage_summary(conn, provider)
            remaining_capacity[provider] = min(
                (item["maximum"] - item["used"] for item in limits), default=0
            )
        selected = []
        deferred_by_quota = {}
        for task in pending:
            provider = task["provider"]
            if remaining_capacity.get(provider, 0) > 0:
                selected.append(task)
                remaining_capacity[provider] -= 1
            else:
                deferred_by_quota[provider] = deferred_by_quota.get(provider, 0) + 1
        if deferred_by_quota:
            print("Aviso: algumas tarefas permanecerão pendentes por limite local: " +
                  ", ".join(f"{provider} ({count})" for provider, count in sorted(deferred_by_quota.items())))
        pending = selected
        if not pending:
            print("Nenhuma tarefa desta etapa pode ser executada com as cotas locais restantes.", file=sys.stderr)
            return 1

        selected_task_ids = [task["id"] for task in pending]
        print(f"Execução #{args.run_id} — {_safe(run['investigation_name'])}")
        print(f"Investigação: #{run['investigation_id']}")
        print(f"Etapa selecionada: {active_stage} | consultas que serão enviadas ({len(pending)}):")
        for task in pending:
            print(
                f"\n#{task['id']} | {task['sequence']:02d}. {task['facet_id']} | {task['provider']} "
                f"| tags={task['tags']} | limit={task['result_limit']} | page={task['page']}"
            )
            print(f"    Consulta exata: {_safe(task['query'], 200)}")
            print(
                f"    Período: {task['since_date'] or 'sem início'} até "
                f"{task['until_date'] or 'sem fim'} | modo: {task['date_mode']}"
            )
        print("\nO texto exato de cada consulta, filtros temporais e parâmetros será enviado ao provedor.")
        print("Nenhum arquivo local, banco de dados ou trecho privado será anexado automaticamente.")
        print("Cada consulta consome uma requisição da cota local. Falhas de rede também podem consumir cota.")
        try:
            answer = input("Digite EXECUTAR para confirmar as consultas externas: ").strip()
        except EOFError:
            answer = ""
        if answer != "EXECUTAR":
            print("Execução cancelada. Nenhuma requisição foi feita e nenhuma cota foi consumida.")
            return 1

        try:
            result = execute_run(
                conn,
                args.run_id,
                build_handlers(conn, run["investigation_id"], overrides={"hn_search": collect_task}),
                # Autoriza exatamente os IDs mostrados e confirmados acima.
                task_ids=selected_task_ids,
            )
        except KeyboardInterrupt:
            print("\nExecução interrompida. A tarefa ativa permaneceu running para revisão.", file=sys.stderr)
            print("Revise antes de usar --retry-running; a chamada externa pode ter acontecido.", file=sys.stderr)
            return 130
        except OrchestratorError as exc:
            print(str(exc), file=sys.stderr)
            summary = run_summary(conn, args.run_id)
            print("Estado: " + summary["run"]["status"], file=sys.stderr)
            failed_task = conn.execute(
                "SELECT facet_id, last_error FROM orchestration_task "
                "WHERE run_id=? AND status='failed' ORDER BY sequence LIMIT 1",
                (args.run_id,),
            ).fetchone()
            if failed_task:
                print(f"Falha em {failed_task['facet_id']}: {_safe(failed_task['last_error'], 500)}", file=sys.stderr)
            print("Consulte as tarefas com: python -m intel orchestrator tasks " + str(args.run_id), file=sys.stderr)
            return 1

        summary = run_summary(conn, args.run_id)
        usage_by_provider = {provider: governance.usage_summary(conn, provider) for provider in providers}
        cooldowns = {provider: governance.cooldown_remaining(conn, provider) for provider in providers}

    print(f"\nExecução: {result['status']}")
    print(f"Tarefas concluídas nesta chamada: {result['completed_now']}")
    print(f"Tarefas ainda pendentes: {result['pending']}")
    print("Resumo: " + " | ".join(f"{name}: {summary['counts'][name]}" for name in summary["counts"]))
    for provider, items in usage_by_provider.items():
        for item in items:
            window = {"hour": "hora", "day": "dia", "month": "30 dias"}.get(item["window"], item["window"])
            print(f"Cota {provider} ({window}): {item['used']} de {item['maximum']} {item['unit']}")
        if cooldowns.get(provider):
            print(f"Backoff {provider}: aproximadamente {cooldowns[provider]} segundo(s) restante(s).")
    return 0

def cmd_resume(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            result = resume_run(
                conn,
                args.run_id,
                retry_running=args.retry_running,
                retry_failed=args.retry_failed,
            )
        except OrchestratorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        run = get_run(conn, args.run_id)
    print(f"Execução #{args.run_id} preparada para retomada.")
    print(f"Estado: {run['status']} | tarefas pendentes: {result['pending']}")
    print(f"Tarefas running reprogramadas: {result['requeued_running']}")
    print(f"Tarefas failed reprogramadas: {result['requeued_failed']}")
    print("Nenhuma pesquisa foi executada nesta operação.")
    return 0


def register(sub) -> None:
    root = sub.add_parser("orchestrator", aliases=["orch"],
                          help="gerenciar e executar planos de pesquisa persistidos e retomáveis")
    actions = root.add_subparsers(dest="acao", metavar="ação", required=True)

    create = actions.add_parser("create", help="persiste um plano como tarefas sequenciais")
    create.add_argument("--investigation", required=True, metavar="id|nome")
    create.add_argument("--brief", help="briefing; por padrão usa descrição ou nome da investigação")
    create.add_argument("--limit", type=int, default=20, help="resultados por consulta (1 a 50)")
    create.add_argument(
        "--sources", default=",".join(DEFAULT_SOURCES),
        help="fontes separadas por vírgula (hn_algolia,github_issues,stackexchange); padrão: todas",
    )
    create.add_argument(
        "--semantic", action="store_true",
        help="enriquece o plano com Groq (envia tema e metadados resumidos após confirmação explícita)",
    )
    create.set_defaults(func=cmd_create)

    status = actions.add_parser("status", help="mostra o estado e o resumo de uma execução")
    status.add_argument("run_id", type=int)
    status.set_defaults(func=cmd_status)

    tasks = actions.add_parser("tasks", help="lista tarefas ordenadas de uma execução")
    tasks.add_argument("run_id", type=int)
    tasks.set_defaults(func=cmd_tasks)

    execute = actions.add_parser("execute", aliases=["run"], help="executa consultas das fontes autorizadas após mostrar e confirmar o envio")
    execute.add_argument("run_id", type=int)
    execute.add_argument("--max-tasks", type=int, help="máximo de tarefas nesta chamada; cada tarefa consome uma requisição")
    execute.set_defaults(func=cmd_execute)

    resume = actions.add_parser("resume", help="recupera tarefas de uma execução interrompida")
    resume.add_argument("run_id", type=int)
    resume.add_argument("--retry-running", action="store_true",
                        help="confirma reexecução de tarefa interrompida; pode repetir efeito externo")
    resume.add_argument("--retry-failed", action="store_true",
                        help="reprograma tarefas failed que ainda não esgotaram tentativas")
    resume.set_defaults(func=cmd_resume)

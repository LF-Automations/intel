"""Persistência, estados, retomada e execução sequencial de pesquisas.

O módulo controla tarefas e delega efeitos externos a handlers registrados.
A integração concreta com o Hacker News vive em intel.collector.hn.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone

from intel.db import transaction
from intel.planner.core import _canonical_json
from intel.planner.research import DIMENSION_BY_ID, validate_market_research_plan
from intel.investigations import InvestigationError, validar_periodo
from intel.collector.registry import adapter_for_provider, validate_source_options
from intel import hn_search, github_search, stackexchange_search


class OrchestratorError(Exception):
    """Erro de estado, integridade ou operação do orquestrador."""


_TASK_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
_ALLOWED_TAGS = {"story", "comment", "both"}
_ALLOWED_DATE_MODES = {"strict", "priority"}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_error(value: object, limit: int = 1200) -> str:
    text = " ".join(str(value or "Erro sem detalhes").split())
    # Evita inserir controles no terminal/relatório; não tenta interpretar erro.
    text = "".join(ch for ch in text if ch >= " " and ch != "\x7f")
    return text[:limit]


def _validated_plan(plan: dict, investigation_id: int) -> tuple[str, list[dict]]:
    if not isinstance(plan, dict):
        raise OrchestratorError("O plano precisa ser um objeto JSON.")
    if plan.get("investigation_id") not in (None, investigation_id):
        raise OrchestratorError("O plano pertence a outra investigação.")
    queries = plan.get("queries")
    if not isinstance(queries, list) or not queries:
        raise OrchestratorError("O plano não contém consultas executáveis.")
    if len(queries) > 100:
        raise OrchestratorError("O plano excede o limite local de 100 tarefas.")

    temporal = plan.get("temporal_filter")
    if not isinstance(temporal, dict):
        raise OrchestratorError("O plano não contém filtros temporais válidos.")
    since = temporal.get("since")
    until = temporal.get("until")
    date_mode = temporal.get("date_mode", "strict")
    if date_mode not in _ALLOWED_DATE_MODES:
        raise OrchestratorError("Modo temporal inválido no plano.")
    try:
        since, until, date_mode = validar_periodo(since, until, date_mode)
    except InvestigationError as exc:
        raise OrchestratorError(f"Período inválido no plano: {exc}") from exc

    canonical = dict(plan)
    supplied_hash = canonical.pop("plan_hash", None)
    computed_hash = hashlib.sha256(_canonical_json(canonical).encode("utf-8")).hexdigest()
    if not isinstance(supplied_hash, str) or supplied_hash != computed_hash:
        raise OrchestratorError("Hash do plano inválido; gere novamente a prévia.")

    research_plan = plan.get("market_research_plan")
    if research_plan is not None:
        try:
            validate_market_research_plan(research_plan)
        except ValueError as exc:
            raise OrchestratorError(f"Contrato de pesquisa de mercado inválido: {exc}") from exc
        if research_plan.get("input", {}).get("topic") != plan.get("brief"):
            raise OrchestratorError("Tema do contrato de pesquisa não corresponde ao briefing do plano.")

    validated = []
    seen = set()
    for index, item in enumerate(queries, start=1):
        if not isinstance(item, dict):
            raise OrchestratorError(f"Consulta {index} inválida.")
        query_id = item.get("query_id")
        facet_id = item.get("facet_id")
        facet = item.get("facet")
        provider = item.get("provider")
        query = item.get("query")
        tags = item.get("tags", "both")
        limit = item.get("limit", 20)
        stage = item.get("stage", "deep")
        language = item.get("language", "und")
        variant = item.get("variant", "facet")
        if not all(isinstance(x, str) and x.strip() for x in (query_id, facet_id, facet, provider, query)):
            raise OrchestratorError(f"Consulta {index} contém campos textuais vazios.")
        dimension_id = item.get("dimension_id", "problems_and_impacts")
        if dimension_id not in DIMENSION_BY_ID:
            raise OrchestratorError(f"Dimensão de pesquisa inválida na consulta {query_id}.")
        if query_id in seen:
            raise OrchestratorError(f"Identificador de consulta duplicado: {query_id}.")
        seen.add(query_id)
        adapter = adapter_for_provider(provider)
        if adapter is None:
            raise OrchestratorError(f"Provedor ainda não possui adaptador de coleta: {provider}.")
        if tags not in _ALLOWED_TAGS:
            raise OrchestratorError(f"Filtro de tags inválido na consulta {query_id}.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise OrchestratorError(f"Limite inválido na consulta {query_id}.")
        try:
            if provider == "hn_algolia":
                query = hn_search.validar_consulta(query)
            elif provider == "github_issues":
                query = github_search.validate_query(query)
            elif provider == "stackexchange":
                query = stackexchange_search.validate_query(query)
            else:
                if len(query) > 200:
                    raise ValueError("excede 200 caracteres")
        except (ValueError, hn_search.SearchError) as exc:
            raise OrchestratorError(f"Consulta {query_id} inválida: {exc}") from exc
        try:
            source_options = validate_source_options(provider, item.get("source_options", {}))
        except ValueError as exc:
            raise OrchestratorError(f"Opções da consulta {query_id} inválidas: {exc}") from exc
        if stage not in ("broad", "deep"):
            raise OrchestratorError(f"Etapa inválida na consulta {query_id}.")
        if language not in ("pt", "en", "und"):
            raise OrchestratorError(f"Idioma inválido na consulta {query_id}.")
        if variant not in ("canonical", "alternative", "facet", "source_specific"):
            raise OrchestratorError(f"Variante inválida na consulta {query_id}.")
        validated.append({
            "query_id": query_id,
            "facet_id": facet_id,
            "facet": facet,
            "provider": provider,
            "task_type": adapter.task_type,
            "stage": stage,
            "language": language,
            "variant": variant,
            "query": query,
            "tags": tags,
            "limit": limit,
            "page": 0,
            "since": since,
            "until": until,
            "date_mode": date_mode,
            "question": str(item.get("question", "")),
            "purpose": str(item.get("purpose", "")),
            "problem_cluster_id": str(item.get("problem_cluster_id", "unclassified")),
            "dimension_id": str(item.get("dimension_id", "problems_and_impacts")),
            "intent": str(item.get("intent", "problem_discovery")),
            "query_role": str(item.get("query_role", "primary")),
            "source_fit": str(item.get("source_fit", "not_assessed")),
            "source_options": source_options,
        })
    return computed_hash, validated


def create_run(conn, investigation_id: int, plan: dict, *, now: str | None = None) -> int:
    """Persiste plano e tarefas; repetir o mesmo plano retorna a execução existente."""
    if isinstance(investigation_id, bool) or not isinstance(investigation_id, int) or investigation_id <= 0:
        raise OrchestratorError("ID de investigação inválido.")
    row = conn.execute("SELECT id FROM investigation WHERE id=?", (investigation_id,)).fetchone()
    if row is None:
        raise OrchestratorError(f"Investigação não encontrada: {investigation_id}.")
    plan_hash, queries = _validated_plan(plan, investigation_id)
    payload = dict(plan)
    plan_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    stamp = now or _now()

    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO orchestration_run "
            "(investigation_id, plan_hash, plan_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (investigation_id, plan_hash, plan_json, stamp, stamp),
        )
        run = conn.execute(
            "SELECT id FROM orchestration_run WHERE investigation_id=? AND plan_hash=?",
            (investigation_id, plan_hash),
        ).fetchone()
        run_id = run["id"]
        for index, item in enumerate(queries, start=1):
            key_material = f"{plan_hash}\0{item['query_id']}\0{item['query']}\0{item['page']}"
            task_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
            task_payload = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            conn.execute(
                "INSERT OR IGNORE INTO orchestration_task "
                "(run_id, task_key, sequence, task_type, facet_id, facet, provider, query, tags, "
                "result_limit, page, since_date, until_date, date_mode, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, task_key, index, item["task_type"], item["facet_id"], item["facet"], item["provider"],
                 item["query"], item["tags"], item["limit"], item["page"], item["since"],
                 item["until"], item["date_mode"], task_payload, stamp, stamp),
            )
    return run_id


def get_run(conn, run_id: int):
    return conn.execute(
        "SELECT r.*, i.name AS investigation_name FROM orchestration_run r "
        "JOIN investigation i ON i.id=r.investigation_id WHERE r.id=?", (run_id,)
    ).fetchone()


def list_tasks(conn, run_id: int):
    return conn.execute(
        "SELECT * FROM orchestration_task WHERE run_id=? ORDER BY sequence", (run_id,)
    ).fetchall()


def run_summary(conn, run_id: int) -> dict:
    run = get_run(conn, run_id)
    if run is None:
        raise OrchestratorError(f"Execução não encontrada: #{run_id}.")
    counts = {name: 0 for name in ("pending", "running", "completed", "failed", "skipped")}
    for row in conn.execute(
        "SELECT status, COUNT(*) AS total FROM orchestration_task WHERE run_id=? GROUP BY status",
        (run_id,),
    ):
        counts[row["status"]] = row["total"]
    return {"run": run, "counts": counts, "total": sum(counts.values())}


def _refresh_run_status(conn, run_id: int, *, now: str | None = None) -> str:
    stamp = now or _now()
    rows = conn.execute(
        "SELECT status, COUNT(*) AS total FROM orchestration_task WHERE run_id=? GROUP BY status",
        (run_id,),
    ).fetchall()
    counts = {r["status"]: r["total"] for r in rows}
    if counts.get("failed", 0):
        status = "failed"
    elif counts.get("running", 0):
        status = "running"
    elif counts.get("pending", 0):
        status = "running"
    else:
        status = "completed"
    conn.execute(
        "UPDATE orchestration_run SET status=?, updated_at=?, "
        "finished_at=CASE WHEN ? IN ('completed','failed') THEN ? ELSE NULL END WHERE id=?",
        (status, stamp, status, stamp, run_id),
    )
    return status


def _validated_task_ids(conn, run_id: int, task_ids, *, require_pending: bool = False) -> tuple[int, ...]:
    """Valida uma allow-list de IDs e, opcionalmente, exige que todos estejam pending."""
    if not isinstance(task_ids, (list, tuple)) or not task_ids:
        raise OrchestratorError("task_ids precisa ser uma lista ou tupla não vazia de IDs.")
    ids = tuple(task_ids)
    if any(isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0 for task_id in ids):
        raise OrchestratorError("Cada item de task_ids precisa ser um ID inteiro positivo.")
    if len(set(ids)) != len(ids):
        raise OrchestratorError("task_ids não pode conter IDs duplicados.")

    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT id, status FROM orchestration_task WHERE run_id=? AND id IN ({placeholders})",
        (run_id, *ids),
    ).fetchall()
    by_id = {row["id"]: row["status"] for row in rows}
    missing = [task_id for task_id in ids if task_id not in by_id]
    if missing:
        formatted = ", ".join(f"#{task_id}" for task_id in missing)
        raise OrchestratorError(
            f"Tarefa(s) {formatted} não pertence(m) à execução #{run_id} ou não existe(m)."
        )
    if require_pending:
        stale = [task_id for task_id in ids if by_id[task_id] != "pending"]
        if stale:
            details = ", ".join(f"#{task_id} (status={by_id[task_id]})" for task_id in stale)
            raise OrchestratorError(f"Tarefa(s) selecionada(s) não está(ão) pending: {details}.")
    return ids


def claim_next_task(conn, run_id: int, *, task_ids=None, now: str | None = None):
    """Reivindica atomicamente a próxima tarefa; task_ids limita a allow-list quando informada."""
    stamp = now or _now()
    with transaction(conn):
        run = conn.execute("SELECT status FROM orchestration_run WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise OrchestratorError(f"Execução não encontrada: #{run_id}.")
        if run["status"] == "completed":
            return None
        if run["status"] not in ("pending", "running"):
            raise OrchestratorError(f"A execução está {run['status']}; retome-a antes de executar.")
        active = conn.execute(
            "SELECT COUNT(*) FROM orchestration_task WHERE run_id=? AND status='running'", (run_id,)
        ).fetchone()[0]
        if active:
            raise OrchestratorError(
                "Já existe uma tarefa running nesta execução. Revise-a e use resume --retry-running "
                "se o processo anterior foi interrompido."
            )
        if task_ids is None:
            task = conn.execute(
                "SELECT id FROM orchestration_task WHERE run_id=? AND status='pending' "
                "ORDER BY sequence LIMIT 1", (run_id,),
            ).fetchone()
        else:
            allowed_ids = _validated_task_ids(conn, run_id, task_ids, require_pending=False)
            placeholders = ",".join("?" for _ in allowed_ids)
            task = conn.execute(
                f"SELECT id FROM orchestration_task WHERE run_id=? AND status='pending' "
                f"AND id IN ({placeholders}) ORDER BY sequence LIMIT 1",
                (run_id, *allowed_ids),
            ).fetchone()
        if task is None:
            _refresh_run_status(conn, run_id, now=stamp)
            return None
        task_state = conn.execute(
            "SELECT t.attempts, t.max_attempts, "
            "EXISTS (SELECT 1 FROM search_run sr WHERE sr.orchestration_task_id=t.id) AS has_persisted_result "
            "FROM orchestration_task t WHERE t.id=? AND t.run_id=?",
            (task["id"], run_id),
        ).fetchone()
        if task_state["attempts"] >= task_state["max_attempts"] and not task_state["has_persisted_result"]:
            raise OrchestratorError(
                f"A tarefa #{task['id']} atingiu max_attempts; nenhuma nova chamada foi iniciada."
            )
        conn.execute(
            "UPDATE orchestration_task SET status='running', "
            "started_at=?, finished_at=NULL, updated_at=? WHERE id=? AND status='pending'",
            (stamp, stamp, task["id"]),
        )
        conn.execute(
            "UPDATE orchestration_run SET status='running', started_at=COALESCE(started_at, ?), "
            "updated_at=?, finished_at=NULL WHERE id=?",
            (stamp, stamp, run_id),
        )
        return conn.execute("SELECT * FROM orchestration_task WHERE id=?", (task["id"],)).fetchone()


def mark_task_attempt(conn, task_id: int, *, now: str | None = None) -> None:
    """Registra uma tentativa externa imediatamente antes de iniciar a conexão."""
    stamp = now or _now()
    with transaction(conn):
        task = conn.execute(
            "SELECT status, attempts, max_attempts FROM orchestration_task WHERE id=?",
            (task_id,),
        ).fetchone()
        if task is None:
            raise OrchestratorError(f"Tarefa não encontrada: #{task_id}.")
        if task["status"] != "running":
            raise OrchestratorError(
                f"Só tarefas running podem iniciar uma tentativa (estado atual: {task['status']})."
            )
        if task["attempts"] >= task["max_attempts"]:
            raise OrchestratorError(f"A tarefa #{task_id} atingiu max_attempts.")
        cursor = conn.execute(
            "UPDATE orchestration_task SET attempts=attempts+1, updated_at=? "
            "WHERE id=? AND status='running' AND attempts < max_attempts",
            (stamp, task_id),
        )
        if cursor.rowcount != 1:
            raise OrchestratorError(f"Não foi possível registrar a tentativa externa da tarefa #{task_id}.")


def return_task_to_pending(conn, task_id: int, reason: object, *, now: str | None = None) -> None:
    """Devolve para pending uma tarefa que falhou antes do início externo."""
    stamp = now or _now()
    detail = _clean_error(reason)
    with transaction(conn):
        task = conn.execute(
            "SELECT run_id, status FROM orchestration_task WHERE id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise OrchestratorError(f"Tarefa não encontrada: #{task_id}.")
        if task["status"] != "running":
            raise OrchestratorError(
                f"Só tarefas running podem voltar para pending (estado atual: {task['status']})."
            )
        conn.execute(
            "UPDATE orchestration_task SET status='pending', last_error=?, finished_at=NULL, updated_at=? "
            "WHERE id=? AND status='running'",
            (detail, stamp, task_id),
        )
        conn.execute(
            "UPDATE orchestration_run SET status='paused', last_error=?, updated_at=?, finished_at=NULL "
            "WHERE id=?",
            (detail, stamp, task["run_id"]),
        )


def complete_task(conn, task_id: int, result: dict | None = None, *, now: str | None = None) -> None:
    stamp = now or _now()
    try:
        result_json = json.dumps(result or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise OrchestratorError("Resultado da tarefa não pode ser serializado em JSON.") from exc
    if len(result_json.encode("utf-8")) > 65536:
        raise OrchestratorError("Resultado da tarefa excede o limite local de 64 KiB.")
    with transaction(conn):
        task = conn.execute("SELECT run_id, status FROM orchestration_task WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise OrchestratorError(f"Tarefa não encontrada: #{task_id}.")
        if task["status"] != "running":
            raise OrchestratorError(f"Só tarefas running podem ser concluídas (estado atual: {task['status']}).")
        conn.execute(
            "UPDATE orchestration_task SET status='completed', result_json=?, last_error=NULL, "
            "finished_at=?, updated_at=? WHERE id=?",
            (result_json, stamp, stamp, task_id),
        )
        _refresh_run_status(conn, task["run_id"], now=stamp)


def fail_task(conn, task_id: int, error: object, *, now: str | None = None) -> None:
    stamp = now or _now()
    detail = _clean_error(error)
    with transaction(conn):
        task = conn.execute("SELECT run_id, status FROM orchestration_task WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise OrchestratorError(f"Tarefa não encontrada: #{task_id}.")
        if task["status"] != "running":
            raise OrchestratorError(f"Só tarefas running podem falhar (estado atual: {task['status']}).")
        conn.execute(
            "UPDATE orchestration_task SET status='failed', last_error=?, finished_at=?, updated_at=? WHERE id=?",
            (detail, stamp, stamp, task_id),
        )
        conn.execute(
            "UPDATE orchestration_run SET status='failed', last_error=?, updated_at=?, finished_at=? WHERE id=?",
            (detail, stamp, stamp, task["run_id"]),
        )


def skip_task(conn, task_id: int, reason: str, *, now: str | None = None) -> None:
    stamp = now or _now()
    detail = _clean_error(reason)
    with transaction(conn):
        task = conn.execute("SELECT run_id, status FROM orchestration_task WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise OrchestratorError(f"Tarefa não encontrada: #{task_id}.")
        if task["status"] not in ("pending", "failed"):
            raise OrchestratorError("Somente tarefas pending ou failed podem ser ignoradas.")
        conn.execute(
            "UPDATE orchestration_task SET status='skipped', last_error=?, finished_at=?, updated_at=? WHERE id=?",
            (detail, stamp, stamp, task_id),
        )
        _refresh_run_status(conn, task["run_id"], now=stamp)


def pause_run(conn, run_id: int, *, now: str | None = None) -> None:
    stamp = now or _now()
    with transaction(conn):
        run = conn.execute("SELECT status FROM orchestration_run WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise OrchestratorError(f"Execução não encontrada: #{run_id}.")
        if run["status"] not in ("pending", "running"):
            raise OrchestratorError(f"Não é possível pausar uma execução {run['status']}.")
        active = conn.execute(
            "SELECT COUNT(*) FROM orchestration_task WHERE run_id=? AND status='running'", (run_id,)
        ).fetchone()[0]
        if active:
            raise OrchestratorError("Não é possível pausar enquanto uma tarefa está running.")
        conn.execute(
            "UPDATE orchestration_run SET status='paused', updated_at=?, finished_at=NULL WHERE id=?",
            (stamp, run_id),
        )


def resume_run(conn, run_id: int, *, retry_running: bool = False,
               retry_failed: bool = False, now: str | None = None) -> dict:
    """Reabre execução interrompida; tarefas running exigem confirmação explícita."""
    stamp = now or _now()
    with transaction(conn):
        run = conn.execute("SELECT status FROM orchestration_run WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise OrchestratorError(f"Execução não encontrada: #{run_id}.")
        if run["status"] == "completed":
            raise OrchestratorError("Esta execução já foi concluída e não pode ser retomada.")
        running_rows = conn.execute(
            "SELECT t.id, t.attempts, t.max_attempts, "
            "EXISTS (SELECT 1 FROM search_run sr WHERE sr.orchestration_task_id=t.id) AS has_persisted_result "
            "FROM orchestration_task t WHERE t.run_id=? AND t.status='running'",
            (run_id,),
        ).fetchall()
        running = len(running_rows)
        failed_rows = conn.execute(
            "SELECT t.id, t.attempts, t.max_attempts, "
            "EXISTS (SELECT 1 FROM search_run sr WHERE sr.orchestration_task_id=t.id) AS has_persisted_result "
            "FROM orchestration_task t WHERE t.run_id=? AND t.status='failed'",
            (run_id,),
        ).fetchall()
        if running and not retry_running:
            raise OrchestratorError(
                "Há tarefas que ficaram running. Use --retry-running somente após revisar: "
                "uma chamada externa pode ter acontecido antes da interrupção e ser repetida."
            )
        exhausted_running = [
            row for row in running_rows
            if row["attempts"] >= row["max_attempts"] and not row["has_persisted_result"]
        ]
        if exhausted_running and retry_running:
            ids = ", ".join(f"#{row['id']}" for row in exhausted_running)
            raise OrchestratorError(
                f"Tarefa(s) running {ids} já atingiu(ram) max_attempts e não pode(m) ser reprogramada(s)."
            )
        if failed_rows and not retry_failed:
            raise OrchestratorError("Há tarefas failed. Use --retry-failed para reprogramá-las explicitamente.")
        exhausted = [
            row for row in failed_rows
            if row["attempts"] >= row["max_attempts"] and not row["has_persisted_result"]
        ]
        if exhausted:
            raise OrchestratorError("Algumas tarefas atingiram max_attempts e não podem ser reprogramadas.")
        note = "Reprogramada após interrupção; efeito externo pode ter ocorrido e ser repetido."
        if running:
            conn.execute(
                "UPDATE orchestration_task SET status='pending', last_error=?, finished_at=NULL, updated_at=? "
                "WHERE run_id=? AND status='running'", (note, stamp, run_id),
            )
        if failed_rows:
            conn.execute(
                "UPDATE orchestration_task SET status='pending', last_error=COALESCE(last_error,'') || ? , "
                "finished_at=NULL, updated_at=? WHERE run_id=? AND status='failed'",
                ("\nReprogramada pelo usuário.", stamp, run_id),
            )
        conn.execute(
            "UPDATE orchestration_run SET status='pending', last_error=NULL, updated_at=?, finished_at=NULL "
            "WHERE id=?", (stamp, run_id),
        )
        return {
            "requeued_running": running,
            "requeued_failed": len(failed_rows),
            "pending": conn.execute(
                "SELECT COUNT(*) FROM orchestration_task WHERE run_id=? AND status='pending'", (run_id,)
            ).fetchone()[0],
        }


def execute_run(conn, run_id: int, handlers: dict, *, max_tasks: int | None = None,
                task_ids=None, now_fn=None) -> dict:
    """Executa tarefas; attempts só aumenta quando a conexão externa vai começar.

    Sem task_ids, preserva a execução sequencial histórica. Com task_ids, apenas
    tarefas dessa allow-list podem ser reivindicadas.
    Os handlers recebem `_mark_external_attempt`, callback idempotente que deve
    ser encaminhado até o cliente HTTP seguro.
    """
    if not isinstance(handlers, dict):
        raise OrchestratorError("handlers precisa ser um mapa de executores.")
    if max_tasks is not None and (isinstance(max_tasks, bool) or not isinstance(max_tasks, int) or max_tasks < 1):
        raise OrchestratorError("max_tasks precisa ser um inteiro positivo.")
    if task_ids is not None and max_tasks is not None:
        raise OrchestratorError("Informe task_ids ou max_tasks, não ambos.")

    run = get_run(conn, run_id)
    if run is None:
        raise OrchestratorError(f"Execução não encontrada: #{run_id}.")
    all_tasks = list_tasks(conn, run_id)
    if task_ids is None:
        allowed_ids = None
        tasks_to_validate = all_tasks
    else:
        allowed_ids = _validated_task_ids(conn, run_id, task_ids, require_pending=True)
        tasks_by_id = {task["id"]: task for task in all_tasks}
        tasks_to_validate = [tasks_by_id[task_id] for task_id in allowed_ids]

    for task in tasks_to_validate:
        if task["status"] in ("pending", "failed") and task["task_type"] not in handlers:
            raise OrchestratorError(f"Não há executor registrado para {task['task_type']}.")

    completed = 0
    while max_tasks is None or completed < max_tasks:
        task = claim_next_task(
            conn,
            run_id,
            task_ids=allowed_ids,
            now=now_fn() if now_fn else None,
        )
        if task is None:
            break

        external_attempt_started = False

        def mark_external_attempt():
            nonlocal external_attempt_started
            if external_attempt_started:
                return
            mark_task_attempt(conn, task["id"], now=now_fn() if now_fn else None)
            # Só marca localmente depois que o incremento transacional foi confirmado.
            external_attempt_started = True

        task_dict = dict(task)
        task_dict["_mark_external_attempt"] = mark_external_attempt
        try:
            task_dict["payload"] = json.loads(task["payload_json"])
            result = handlers[task["task_type"]](task_dict)
            complete_task(conn, task["id"], result, now=now_fn() if now_fn else None)
        except sqlite3.Error as exc:
            # Se o erro ocorreu antes do marcador, tente devolver a tarefa para
            # pending. Se o banco continuar indisponível, preserve a exceção e
            # deixe a tarefa running para revisão; nunca marque uma chamada como
            # iniciada sem o commit do marcador.
            if external_attempt_started:
                raise
            try:
                return_task_to_pending(
                    conn, task["id"], f"Falha SQLite antes da comunicação externa: {exc}",
                    now=now_fn() if now_fn else None,
                )
            except sqlite3.Error:
                raise exc
            raise OrchestratorError(
                f"Falha do SQLite antes da comunicação externa na tarefa #{task['id']}. "
                "A tarefa voltou para pending e não consumiu tentativa."
            ) from exc
        except Exception as exc:
            if external_attempt_started:
                fail_task(
                    conn, task["id"], f"{type(exc).__name__}: {exc}",
                    now=now_fn() if now_fn else None,
                )
                raise OrchestratorError(
                    f"Execução interrompida na tarefa #{task['id']}; a tentativa externa foi registrada."
                ) from exc
            return_task_to_pending(
                conn, task["id"], f"Falha local antes da comunicação externa: {type(exc).__name__}: {exc}",
                now=now_fn() if now_fn else None,
            )
            raise OrchestratorError(
                f"Execução pausada antes de iniciar a comunicação externa na tarefa #{task['id']}. "
                "A tarefa voltou para pending e não consumiu tentativa. "
                f"Motivo: {_clean_error(exc)}"
            ) from exc
        completed += 1

    remaining = conn.execute(
        "SELECT COUNT(*) FROM orchestration_task WHERE run_id=? AND status='pending'", (run_id,)
    ).fetchone()[0]
    if remaining:
        pause_run(conn, run_id, now=now_fn() if now_fn else None)
    else:
        with transaction(conn):
            _refresh_run_status(conn, run_id, now=now_fn() if now_fn else None)
    return {"completed_now": completed, "pending": remaining, "status": get_run(conn, run_id)["status"]}

"""Executor de tarefas do Hacker News Algolia para o orquestrador."""

from __future__ import annotations

import json

from intel import hn_search, search_store
from intel.collector.common import external_attempt_callback
from intel.governance import GovernanceError


class CollectorError(Exception):
    """Erro de integração do coletor, próprio para registro na tarefa."""


def collect_task(
    conn,
    task: dict,
    *,
    investigation_id: int,
    fetch=None,
    now=None,
    environ=None,
) -> dict:
    """Executa e persiste uma tarefa hn_search.

    Antes da chamada externa, verifica se a tarefa já possui um search_run
    persistido. Isso evita uma segunda chamada quando o processo caiu depois
    de salvar os resultados, mas antes de marcar a tarefa como completed.
    Uma queda depois da resposta HTTP e antes da persistência ainda pode exigir
    repetição explícita; HTTP + SQLite não oferecem transação distribuída.
    """
    task_id = task.get("id")
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
        raise CollectorError("ID de tarefa inválido.")
    if task.get("task_type") != "hn_search":
        raise CollectorError(f"Tipo de tarefa não suportado: {task.get('task_type')}.")
    if task.get("status") != "running":
        raise CollectorError("A tarefa precisa estar running antes da coleta.")

    existing = search_store.get_run_for_task(conn, task_id)
    if existing is not None:
        return _result_summary(conn, existing, reused=True)

    provider = task.get("provider")
    if provider != hn_search.PROVIDER:
        raise CollectorError(f"Provedor não suportado pelo coletor: {provider}.")

    query = task.get("query")
    tags = task.get("tags") or "both"
    limit = task.get("result_limit")
    page = task.get("page")
    since = task.get("since_date")
    until = task.get("until_date")
    date_mode = task.get("date_mode") or "strict"
    mark_external_attempt = external_attempt_callback(conn, task, task_id)

    try:
        result = hn_search.search(
            conn,
            query,
            tags=tags,
            limit=limit,
            page=page,
            investigation_id=investigation_id,
            since=since,
            until=until,
            date_mode=date_mode,
            fetch=fetch,
            now=now,
            environ=environ,
            on_request_start=mark_external_attempt,
        )
        run_id = search_store.save_run(
            conn,
            result,
            investigation_id,
            orchestration_task_id=task_id,
        )
    except Exception:
        # A exceção é registrada pelo orquestrador como falha da tarefa.
        raise

    saved = search_store.get_run_for_task(conn, task_id)
    if saved is None or saved["id"] != run_id:
        raise CollectorError("A busca foi executada, mas não foi possível confirmar sua persistência.")
    return _result_summary(conn, saved, reused=False)


def _result_summary(conn, run, *, reused: bool) -> dict:
    saved_hits = conn.execute(
        "SELECT COUNT(*) FROM search_hit WHERE run_id=?", (run["id"],)
    ).fetchone()[0]
    unique_documents = conn.execute(
        "SELECT COUNT(DISTINCT document_id) FROM search_hit WHERE run_id=?",
        (run["id"],),
    ).fetchone()[0]
    try:
        stored_params = json.loads(run["params"] or "{}")
    except (TypeError, ValueError):
        stored_params = {}
    metrics = stored_params.get("metrics", {}) if isinstance(stored_params, dict) else {}
    return {
        "search_run_id": run["id"],
        "provider": run["provider"],
        "query": run["query"],
        "total_hits": run["total_hits"],
        "saved_hits": saved_hits,
        "unique_documents": unique_documents,
        "metrics": metrics,
        "reused_persisted_result": reused,
    }

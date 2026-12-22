"""Helpers compartilhados por coletores que persistem no search_store."""

from intel import search_store


class CollectorError(Exception):
    """Erro operacional de um coletor."""


def external_attempt_callback(conn, task: dict, task_id: int):
    """Retorna o marcador do orquestrador ou um fallback para uso direto do coletor."""
    callback = task.get("_mark_external_attempt")
    if callback is not None:
        if not callable(callback):
            raise CollectorError("Marcador de tentativa externa inválido.")
        return callback

    def mark_direct_attempt():
        # Import tardio evita ciclo: o store carrega o registro de adaptadores.
        from intel.orchestrator.store import mark_task_attempt
        mark_task_attempt(conn, task_id)

    return mark_direct_attempt


def validate_running_task(task: dict, expected_type: str) -> int:
    task_id = task.get("id")
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
        raise CollectorError("ID de tarefa inválido.")
    if task.get("task_type") != expected_type:
        raise CollectorError(f"Tipo de tarefa não suportado: {task.get('task_type')}.")
    if task.get("status") != "running":
        raise CollectorError("A tarefa precisa estar running antes da coleta.")
    return task_id


def existing_result(conn, task_id: int):
    run = search_store.get_run_for_task(conn, task_id)
    return summarize_result(conn, run, reused=True) if run is not None else None


def save_result(conn, result, investigation_id: int, task_id: int):
    run_id = search_store.save_run(
        conn, result, investigation_id, orchestration_task_id=task_id
    )
    saved = search_store.get_run_for_task(conn, task_id)
    if saved is None or saved["id"] != run_id:
        raise CollectorError("A busca foi executada, mas não foi possível confirmar sua persistência.")
    return summarize_result(conn, saved, reused=False)


def summarize_result(conn, run, *, reused: bool):
    saved_hits = conn.execute(
        "SELECT COUNT(*) FROM search_hit WHERE run_id=?", (run["id"],)
    ).fetchone()[0]
    unique_documents = conn.execute(
        "SELECT COUNT(DISTINCT document_id) FROM search_hit WHERE run_id=?", (run["id"],)
    ).fetchone()[0]
    import json
    try:
        stored_params = json.loads(run["params"] or "{}")
    except (TypeError, ValueError):
        stored_params = {}
    metrics = stored_params.get("metrics", {}) if isinstance(stored_params, dict) else {}
    result_quality = stored_params.get("result_quality", {}) if isinstance(stored_params, dict) else {}
    return {
        "search_run_id": run["id"],
        "provider": run["provider"],
        "query": run["query"],
        "total_hits": run["total_hits"],
        "saved_hits": saved_hits,
        "unique_documents": unique_documents,
        "metrics": metrics,
        "result_quality": result_quality,
        "reused_persisted_result": reused,
    }

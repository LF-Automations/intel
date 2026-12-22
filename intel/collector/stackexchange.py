"""Executor idempotente de tarefas de pesquisa Stack Exchange."""

from __future__ import annotations

from intel import stackexchange_search
from intel.collector.common import (
    existing_result, external_attempt_callback, save_result, validate_running_task,
)

TASK_TYPE = "stackexchange_search"


def collect_task(conn, task: dict, *, investigation_id: int, fetch=None, now=None, environ=None):
    task_id = validate_running_task(task, TASK_TYPE)
    existing = existing_result(conn, task_id)
    if existing is not None:
        return existing
    mark_external_attempt = external_attempt_callback(conn, task, task_id)
    if task.get("provider") != stackexchange_search.PROVIDER:
        raise ValueError(f"Provedor incompatível para {TASK_TYPE}.")
    payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
    options = payload.get("source_options") if isinstance(payload.get("source_options"), dict) else {}
    result = stackexchange_search.search(
        conn,
        task.get("query"),
        site=options.get("site", "stackoverflow"),
        limit=task.get("result_limit", 20),
        page=task.get("page", 0),
        since=task.get("since_date"),
        until=task.get("until_date"),
        date_mode=task.get("date_mode") or "strict",
        sort=options.get("sort", "relevance"),
        investigation_id=investigation_id,
        fetch=fetch,
        now=now,
        environ=environ,
        on_request_start=mark_external_attempt,
    )
    return save_result(conn, result, investigation_id, task_id)

"""Orquestração sequencial e persistente de pesquisas."""

from intel.orchestrator.store import (
    OrchestratorError,
    claim_next_task,
    complete_task,
    create_run,
    execute_run,
    fail_task,
    get_run,
    list_tasks,
    pause_run,
    run_summary,
    resume_run,
    skip_task,
)

__all__ = [
    "OrchestratorError", "create_run", "get_run", "list_tasks",
    "run_summary", "resume_run", "claim_next_task", "complete_task",
    "fail_task", "skip_task", "pause_run", "execute_run",
]

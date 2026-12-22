"""Persistência das buscas, ocorrências e documentos globais deduplicados."""

import json

from intel.db import transaction
from intel.source_versions import ensure_current_version
from intel.sources import ensure_source
from intel.search_quality import assess_search_quality
from intel.hn_search import SearchResult


def save_run(conn, result: SearchResult, investigation_id=None, *, orchestration_task_id=None) -> int:
    """Grava a execução e as ocorrências; documentos são únicos por provedor/ID.

    Quando associada a uma tarefa do orquestrador, a operação é idempotente:
    uma segunda persistência para a mesma tarefa devolve o search_run existente.
    """
    if orchestration_task_id is not None and (
        isinstance(orchestration_task_id, bool)
        or not isinstance(orchestration_task_id, int)
        or orchestration_task_id <= 0
    ):
        raise ValueError("orchestration_task_id precisa ser um inteiro positivo.")
    with transaction(conn):
        if orchestration_task_id is not None:
            task = conn.execute(
                "SELECT t.status, t.provider, t.query, r.investigation_id "
                "FROM orchestration_task t JOIN orchestration_run r ON r.id=t.run_id "
                "WHERE t.id=?",
                (orchestration_task_id,),
            ).fetchone()
            if task is None:
                raise ValueError("Tarefa de orquestração não encontrada.")
            if task["status"] != "running":
                raise ValueError("A busca só pode ser vinculada a uma tarefa running.")
            if task["provider"] != result.provider or task["query"] != result.query:
                raise ValueError("Busca não corresponde ao provedor/consulta da tarefa.")
            if task["investigation_id"] != investigation_id:
                raise ValueError("Busca não corresponde à investigação da tarefa.")
            existing = conn.execute(
                "SELECT id FROM search_run WHERE orchestration_task_id=?",
                (orchestration_task_id,),
            ).fetchone()
            if existing is not None:
                return existing["id"]

        hit_by_id = {}
        for hit in result.hits:
            hit_by_id.setdefault(hit.external_id, hit)
        unique_external_ids = list(hit_by_id)
        known_ids = set()
        if unique_external_ids:
            placeholders = ",".join("?" for _ in unique_external_ids)
            known_ids = {
                row[0] for row in conn.execute(
                    f"SELECT external_id FROM search_document WHERE provider=? AND external_id IN ({placeholders})",
                    [result.provider, *unique_external_ids],
                )
            }

        raw_diagnostics = result.diagnostics if isinstance(result.diagnostics, dict) else {}
        requested_limit = result.params.get("limit")
        valid_count = int(raw_diagnostics.get("valid_items", len(result.hits)))
        raw_count = int(raw_diagnostics.get("raw_items_received", len(result.hits)))
        page_fill = (len(unique_external_ids) / requested_limit * 100
                     if isinstance(requested_limit, int) and requested_limit > 0 else None)
        total_scope = raw_diagnostics.get("total_scope", "all_results")
        total_count_available = raw_diagnostics.get("total_count_available", True)
        api_total = (result.total if total_count_available and total_scope != "current_page"
                     and isinstance(result.total, int) and result.total >= 0 else None)
        incomplete_results = bool(raw_diagnostics.get("incomplete_results", False))
        page_coverage = ((len(unique_external_ids) / api_total * 100)
                         if api_total and not incomplete_results else None)
        valid_rate = (valid_count / raw_count * 100) if raw_count else 0.0
        new_documents = len(unique_external_ids) - len(known_ids)
        new_rate = (new_documents / len(unique_external_ids) * 100
                    if unique_external_ids else 0.0)
        metrics = {
            "api_total_hits": api_total,
            "total_scope": total_scope,
            "incomplete_results": incomplete_results,
            "raw_items_received": raw_count,
            "valid_items": valid_count,
            "invalid_items": int(raw_diagnostics.get("invalid_items", max(0, raw_count - valid_count))),
            "duplicates_in_page": int(raw_diagnostics.get(
                "duplicates_in_page", max(0, len(result.hits) - len(unique_external_ids)))),
            "temporal_drops": int(raw_diagnostics.get("temporal_drops", 0)),
            "unique_documents_in_page": len(unique_external_ids),
            "already_known_documents": len(known_ids),
            "new_documents": new_documents,
            "valid_result_rate_pct": round(valid_rate, 1),
            "page_fill_rate_pct": round(page_fill, 1) if page_fill is not None else None,
            "page_coverage_pct": round(page_coverage, 1) if page_coverage is not None else None,
            "new_document_rate_pct": round(new_rate, 1),
        }
        params = dict(result.params)
        params["metrics"] = metrics
        params["result_quality"] = assess_search_quality(result.query, hit_by_id.values())
        if isinstance(result.diagnostics, dict):
            params["provider_diagnostics"] = result.diagnostics
        cursor = conn.execute(
            "INSERT INTO search_run(provider, query, params, investigation_id, total_hits, orchestration_task_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (result.provider, result.query,
             json.dumps(params, ensure_ascii=False, sort_keys=True), investigation_id,
             result.total, orchestration_task_id),
        )
        run_id = cursor.lastrowid
        for hit in hit_by_id.values():
            source_id = ensure_source(conn, hit.url, result.provider)
            conn.execute(
                """
                INSERT INTO search_document
                    (provider, external_id, kind, url, target_url, title, text, author,
                     published_at, score, source_id, collected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                ON CONFLICT(provider, external_id) DO UPDATE SET
                    last_seen_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                    collected_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                    source_id = COALESCE(search_document.source_id, excluded.source_id),
                    target_url = COALESCE(search_document.target_url, excluded.target_url),
                    title = CASE WHEN excluded.title <> '' THEN excluded.title ELSE search_document.title END,
                    text = CASE WHEN excluded.text <> '' THEN excluded.text ELSE search_document.text END,
                    author = CASE WHEN excluded.author <> '' THEN excluded.author ELSE search_document.author END,
                    published_at = COALESCE(search_document.published_at, excluded.published_at),
                    score = COALESCE(excluded.score, search_document.score)
                """,
                (result.provider, hit.external_id, hit.kind, hit.url, hit.target_url,
                 hit.title, hit.text, hit.author, hit.published_at, hit.score,
                 source_id),
            )
            documento = conn.execute(
                "SELECT id FROM search_document WHERE provider=? AND external_id=?",
                (result.provider, hit.external_id),
            ).fetchone()
            # Snapshot somente após aplicar fallbacks/preservar campos antigos:
            # assim não gravamos versões de hashes intermediários do UPSERT.
            ensure_current_version(conn, documento["id"])
            conn.execute(
                "INSERT OR IGNORE INTO search_hit(run_id, external_id, kind, url, target_url, "
                "title, text, author, published_at, score, document_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, hit.external_id, hit.kind, hit.url, hit.target_url, hit.title,
                 hit.text, hit.author, hit.published_at, hit.score, documento["id"]),
            )
    return run_id


def get_run_for_task(conn, orchestration_task_id: int):
    """Recupera a busca já persistida para uma tarefa, se houver."""
    return conn.execute(
        "SELECT * FROM search_run WHERE orchestration_task_id=?",
        (orchestration_task_id,),
    ).fetchone()


def list_runs(conn, limit: int = 20):
    return conn.execute(
        "SELECT r.id, r.provider, r.query, r.params, r.ran_at, r.total_hits, r.investigation_id, "
        "(SELECT COUNT(*) FROM search_hit h WHERE h.run_id = r.id) AS saved "
        "FROM search_run r ORDER BY r.id DESC LIMIT ?", (limit,)
    ).fetchall()


def get_run(conn, run_id: int):
    """(busca, resultados) ou (None, [])."""
    run = conn.execute("SELECT * FROM search_run WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        return None, []
    hits = conn.execute(
        "SELECT * FROM search_hit WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
    return run, hits


def count_unique_documents(conn, *, investigation_id=None):
    """Conta documentos distintos; ocorrências repetidas em buscas não inflacionam."""
    if investigation_id is None:
        row = conn.execute("SELECT COUNT(*) FROM search_document").fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(DISTINCT h.document_id) FROM search_hit h "
            "JOIN search_run r ON r.id=h.run_id WHERE r.investigation_id=?",
            (investigation_id,),
        ).fetchone()
    return row[0]



def find_documents(conn, query: str, limit: int = 20):
    """Pesquisa documentos salvos no índice FTS5 local (sem tráfego externo)."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("A consulta local não pode ser vazia.")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("O limite precisa estar entre 1 e 100.")
    return conn.execute(
        "SELECT d.*, bm25(search_document_fts) AS relevance "
        "FROM search_document_fts f JOIN search_document d ON d.id=f.rowid "
        "WHERE search_document_fts MATCH ? ORDER BY relevance LIMIT ?",
        (query.strip(), limit),
    ).fetchall()

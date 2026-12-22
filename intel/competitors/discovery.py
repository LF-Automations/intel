"""Descoberta local de menções a concorrentes em documentos já coletados."""

from __future__ import annotations

from intel.competitors import store
from intel.competitors.identity import normalize_name


class DiscoveryError(ValueError):
    """Erro ao consultar menções locais."""


def find_mentions(conn, investigation_id: int, competitor_id: int, *, limit: int = 50) -> list[dict]:
    """Busca aliases como frases no FTS5; não cria evidências nem confirma concorrência."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise DiscoveryError("limit precisa estar entre 1 e 200.")
    if isinstance(investigation_id, bool) or not isinstance(investigation_id, int) or investigation_id <= 0:
        raise DiscoveryError("ID de investigação inválido.")
    if conn.execute("SELECT 1 FROM investigation WHERE id=?", (investigation_id,)).fetchone() is None:
        raise DiscoveryError(f"Investigação não encontrada: #{investigation_id}.")
    relation = conn.execute(
        "SELECT 1 FROM investigation_competitor WHERE investigation_id=? AND competitor_id=?",
        (investigation_id, competitor_id),
    ).fetchone()
    if relation is None:
        raise DiscoveryError("Concorrente não encontrado nesta investigação.")
    aliases = [row["alias"] for row in conn.execute(
        "SELECT alias FROM competitor_alias WHERE competitor_id=? ORDER BY alias COLLATE NOCASE LIMIT 12",
        (competitor_id,),
    ).fetchall()]
    if not aliases:
        return []

    found: dict[int, dict] = {}
    # Limite por alias evita uma consulta enorme e mantém o pico de memória baixo.
    for alias in aliases[:12]:
        try:
            normalized = normalize_name(alias)
        except ValueError:
            continue
        tokens = normalized.split()
        if not tokens:
            continue
        phrase = '"' + " ".join(tokens).replace('"', '""') + '"'
        rows = conn.execute(
            """SELECT DISTINCT d.id, d.provider, d.external_id, d.kind, d.url,
                      d.title, d.published_at, s.name AS source_name
               FROM search_document_fts f
               JOIN search_document d ON d.id=f.rowid
               JOIN search_hit h ON h.document_id=d.id
               JOIN search_run r ON r.id=h.run_id
               LEFT JOIN research_source s ON s.id=d.source_id
               WHERE r.investigation_id=? AND search_document_fts MATCH ?
               ORDER BY d.published_at DESC, d.id DESC LIMIT ?""",
            (investigation_id, phrase, limit),
        ).fetchall()
        for row in rows:
            item = found.setdefault(row["id"], {
                "document": dict(row), "matched_aliases": [], "evidence": [],
            })
            item["matched_aliases"].append(alias)
    results = []
    for document_id, item in found.items():
        evidence_rows = conn.execute(
            """SELECT e.id, e.evidence_type, e.review_status, e.excerpt,
                      v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                      v.source_version_status, v.review_version_status
               FROM evidence e JOIN evidence_source_version_status v ON v.evidence_id=e.id
              WHERE e.investigation_id=? AND e.document_id=? ORDER BY e.id""",
            (investigation_id, document_id),
        ).fetchall()
        item["matched_aliases"] = sorted(set(item["matched_aliases"]), key=str.casefold)
        item["evidence"] = [dict(row) for row in evidence_rows]
        results.append(item)
    results.sort(
        key=lambda item: (
            item["document"]["published_at"] or "",
            item["document"]["id"],
        ),
        reverse=True,
    )
    return results[:limit]

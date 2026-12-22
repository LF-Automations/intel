"""Persistência de clusters de problemas ligados à cadeia de claims/evidências.

O cluster representa uma decisão de agrupamento humano. A claim associada
representa a afirmação sobre o problema; seus suportes/contradições continuam
armazenados em claim_evidence, reutilizando as regras de integridade existentes.
"""

from __future__ import annotations

import sqlite3
import unicodedata
from collections import defaultdict

from intel.competitors.identity import IdentityError, normalize_name
from intel.db import transaction
from intel import knowledge_store

CONTEXT_SCOPES = frozenset({
    "unknown", "software_implementation", "business_workflow", "project_process",
})
CLUSTER_STATUSES = frozenset({"candidate", "needs_review", "accepted", "rejected"})
EVIDENCE_RELATIONS = frozenset({"supports", "contradicts", "context"})
EVIDENCE_STATUSES = frozenset({"candidate", "needs_review", "accepted", "rejected"})
PROBLEM_EVIDENCE_TYPES = frozenset({
    "problem_report", "product_complaint", "negative_experience",
    "feature_request", "opinion_hypothesis", "positive_experience",
})


class ProblemError(ValueError):
    """Erro de validação ou persistência de clusters de problemas."""


def _required(value, field: str, max_length: int = 2000) -> str:
    if not isinstance(value, str):
        raise ProblemError(f"{field} precisa ser um texto.")
    value = value.strip()
    if not value or len(value) > max_length:
        raise ProblemError(f"{field} precisa ter entre 1 e {max_length} caracteres.")
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        raise ProblemError(f"{field} contém caracteres de controle.")
    return value


def _optional(value, field: str, max_length: int = 2000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise ProblemError(f"{field} precisa ser texto com até {max_length} caracteres.")
    if any(unicodedata.category(ch).startswith("C") and ch not in "\n\t" for ch in value):
        raise ProblemError(f"{field} contém caracteres de controle.")
    return value.strip()


def _positive_id(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ProblemError(f"{field} deve ser um inteiro positivo.")
    return value


def _choice(value, allowed, field: str):
    if value not in allowed:
        raise ProblemError(f"{field} inválido. Valores aceitos: {', '.join(sorted(allowed))}.")
    return value


def _validate_investigation(conn, investigation_id: int) -> None:
    _positive_id(investigation_id, "investigation_id")
    if conn.execute("SELECT 1 FROM investigation WHERE id=?", (investigation_id,)).fetchone() is None:
        raise ProblemError(f"Investigação não encontrada: #{investigation_id}.")


def create_cluster(
    conn, *, investigation_id: int, label: str, statement: str,
    theme: str = "", context_scope: str = "unknown",
    target_segment_hypothesis: str = "", notes: str = "",
) -> tuple[int, bool]:
    """Cria cluster + claim canônica atomicamente; repetição idempotente por label."""
    _validate_investigation(conn, investigation_id)
    label = _required(label, "label", 160)
    statement = _required(statement, "statement", 2000)
    theme = _optional(theme, "theme", 120)
    context_scope = _choice(context_scope, CONTEXT_SCOPES, "context_scope")
    segment = _optional(target_segment_hypothesis, "target_segment_hypothesis", 500)
    notes = _optional(notes, "notes", 2000)
    try:
        cluster_key = normalize_name(label)
    except IdentityError as exc:
        raise ProblemError(str(exc)) from exc

    try:
        with transaction(conn):
            existing = conn.execute(
                "SELECT id, claim_id FROM problem_cluster WHERE investigation_id=? AND cluster_key=?",
                (investigation_id, cluster_key),
            ).fetchone()
            if existing is not None:
                claim = conn.execute("SELECT text FROM claim WHERE id=?", (existing["claim_id"],)).fetchone()
                if claim and claim["text"].strip().casefold() == statement.casefold():
                    return existing["id"], False
                raise ProblemError(
                    f"Já existe o cluster #{existing['id']} com esse rótulo nesta investigação. "
                    "Use outro rótulo ou atualize o cluster existente."
                )
            claim_cur = conn.execute(
                "INSERT INTO claim(investigation_id, text, claim_kind, status) VALUES (?, ?, 'hypothesis', 'draft')",
                (investigation_id, statement),
            )
            claim_id = claim_cur.lastrowid
            cluster_cur = conn.execute(
                """INSERT INTO problem_cluster
                   (investigation_id, claim_id, cluster_key, label, theme, context_scope,
                    target_segment_hypothesis, grouping_method, review_status, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'manual', 'candidate', ?)""",
                (investigation_id, claim_id, cluster_key, label, theme, context_scope, segment, notes),
            )
            return cluster_cur.lastrowid, True
    except sqlite3.IntegrityError as exc:
        raise ProblemError("Não foi possível criar o cluster; verifique a investigação e a chave do cluster.") from exc


def list_clusters(conn, investigation_id: int, *, include_rejected: bool = False) -> list[dict]:
    _validate_investigation(conn, investigation_id)
    sql = """SELECT pc.*, c.text AS claim_text, c.claim_kind, c.status AS claim_status
             FROM problem_cluster pc JOIN claim c ON c.id=pc.claim_id
             WHERE pc.investigation_id=?"""
    params: list[object] = [investigation_id]
    if not include_rejected:
        sql += " AND pc.review_status <> 'rejected'"
    sql += " ORDER BY pc.created_at, pc.id"
    rows = conn.execute(sql, params).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        summary = _cluster_evidence_summary(conn, row["claim_id"])
        item.update({
            "support_documents": summary["support_document_count"],
            "contradiction_documents": summary["contradiction_document_count"],
            "support_fingerprints": summary["support_content_fingerprint_count"],
        })
        output.append(item)
    return output


def get_cluster(conn, investigation_id: int, cluster_id: int) -> dict | None:
    _validate_investigation(conn, investigation_id)
    _positive_id(cluster_id, "cluster_id")
    row = conn.execute(
        """SELECT pc.*, c.text AS claim_text, c.claim_kind, c.status AS claim_status
           FROM problem_cluster pc JOIN claim c ON c.id=pc.claim_id
           WHERE pc.investigation_id=? AND pc.id=?""",
        (investigation_id, cluster_id),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["summary"] = _cluster_evidence_summary(conn, row["claim_id"])
    result["evidence"] = [dict(item) for item in conn.execute(
        """SELECT ce.relation, ce.rationale, ce.created_at AS linked_at,
                  e.id AS evidence_id, e.evidence_type, e.review_status AS evidence_status,
                  e.content_kind, e.context_scope, e.classification_current,
                  e.excerpt, e.document_id, e.theme,
                  d.title, d.url, d.published_at, d.author, d.country_context,
                  s.name AS source_name, s.canonical_key AS source_key,
                  v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                  v.source_version_status, v.review_version_status
           FROM claim_evidence ce
           JOIN evidence e ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
           JOIN search_document d ON d.id=e.document_id
           JOIN evidence_source_version_status v ON v.evidence_id=e.id
           LEFT JOIN research_source s ON s.id=d.source_id
           WHERE ce.claim_id=? ORDER BY e.id""",
        (row["claim_id"],),
    ).fetchall()]
    result["history"] = [dict(item) for item in conn.execute(
        """SELECT previous_status, new_status, reason, reviewer, created_at
           FROM problem_cluster_review_event
           WHERE cluster_id=? AND investigation_id=? ORDER BY id""",
        (cluster_id, investigation_id),
    ).fetchall()]
    return result


def add_cluster_evidence(
    conn, *, investigation_id: int, cluster_id: int, evidence_id: int,
    relation: str, rationale: str = "",
) -> bool:
    _validate_investigation(conn, investigation_id)
    _positive_id(cluster_id, "cluster_id")
    _positive_id(evidence_id, "evidence_id")
    relation = _choice(relation, EVIDENCE_RELATIONS, "relation")
    rationale = _optional(rationale, "rationale", 1000)
    row = conn.execute(
        "SELECT claim_id FROM problem_cluster WHERE id=? AND investigation_id=?",
        (cluster_id, investigation_id),
    ).fetchone()
    if row is None:
        raise ProblemError(f"Cluster #{cluster_id} não pertence à investigação #{investigation_id}.")
    try:
        return knowledge_store.relacionar_alegacao_evidencia(
            conn, claim_id=row["claim_id"], evidence_id=evidence_id,
            relation=relation, rationale=rationale,
        )
    except knowledge_store.KnowledgeError as exc:
        raise ProblemError(str(exc)) from exc


def review_cluster(
    conn, *, investigation_id: int, cluster_id: int, status: str,
    reason: str = "", reviewer: str = "local_user",
) -> bool:
    _validate_investigation(conn, investigation_id)
    _positive_id(cluster_id, "cluster_id")
    status = _choice(status, CLUSTER_STATUSES, "status")
    reason = _optional(reason, "reason", 1000)
    reviewer = _required(reviewer, "reviewer", 120)
    if status in {"accepted", "rejected"} and not reason:
        raise ProblemError("Informe --reason ao aceitar ou rejeitar um cluster.")
    with transaction(conn):
        row = conn.execute(
            "SELECT id, claim_id, review_status FROM problem_cluster WHERE id=? AND investigation_id=?",
            (cluster_id, investigation_id),
        ).fetchone()
        if row is None:
            raise ProblemError(f"Cluster #{cluster_id} não encontrado nesta investigação.")
        previous = row["review_status"]
        if previous == status:
            return False
        if status == "accepted":
            support = conn.execute(
                """SELECT 1 FROM claim_evidence ce JOIN evidence e
                     ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                   WHERE ce.claim_id=? AND ce.investigation_id=?
                     AND ce.relation='supports' AND e.review_status='accepted'
                     AND e.reviewed_version_id=(SELECT current_version_id FROM search_document WHERE id=e.document_id)
                   LIMIT 1""",
                (row["claim_id"], investigation_id),
            ).fetchone()
            if support is None:
                raise ProblemError(
                    "Cluster não pode ser aceito: associe ao menos uma evidência accepted como supports."
                )
        conn.execute(
            """INSERT INTO problem_cluster_review_event
               (cluster_id, investigation_id, previous_status, new_status, reason, reviewer)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (cluster_id, investigation_id, previous, status, reason, reviewer),
        )
        conn.execute(
            """UPDATE problem_cluster SET review_status=?,
               updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
               WHERE id=? AND investigation_id=?""",
            (status, cluster_id, investigation_id),
        )
        return True


def list_problem_candidates(
    conn, investigation_id: int, *, status: str = "needs_review",
    scope: str | None = None, limit: int = 50, include_historical: bool = False,
) -> list[dict]:
    _validate_investigation(conn, investigation_id)
    if status not in {"candidate", "needs_review", "accepted", "all"}:
        raise ProblemError("status deve ser candidate, needs_review, accepted ou all.")
    if scope is not None:
        scope = _choice(scope, CONTEXT_SCOPES, "scope")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ProblemError("limit precisa estar entre 1 e 200.")
    where = ["e.investigation_id=?"]
    params: list[object] = [investigation_id]
    if status != "all":
        where.append("e.review_status=?")
        params.append(status)
    else:
        where.append("e.review_status <> 'rejected'")
    if scope:
        where.append("e.context_scope=?")
        params.append(scope)
    if not include_historical:
        where.append("e.classification_current=1")
    sql = f"""SELECT e.id AS evidence_id, e.evidence_type, e.review_status,
                     e.content_kind, e.context_scope, e.classification_current,
                     e.classifier_version, e.theme, e.classification_confidence,
                     e.excerpt, e.document_id, d.title, d.url, d.published_at,
                     d.author, d.country_context, d.content_hash,
                     s.name AS source_name, s.canonical_key AS source_key,
                     v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                     v.source_version_status, v.review_version_status,
                     (SELECT COUNT(DISTINCT d2.id)
                        FROM evidence e2 JOIN search_document d2 ON d2.id=e2.document_id
                       WHERE e2.investigation_id=e.investigation_id
                         AND d2.content_hash=d.content_hash) AS same_hash_documents
              FROM evidence e JOIN search_document d ON d.id=e.document_id
              JOIN evidence_source_version_status v ON v.evidence_id=e.id
              LEFT JOIN research_source s ON s.id=d.source_id
              WHERE {' AND '.join(where)}
              ORDER BY CASE e.review_status WHEN 'accepted' THEN 0
                       WHEN 'needs_review' THEN 1 ELSE 2 END,
                       COALESCE(d.published_at, e.created_at) DESC, e.id DESC
              LIMIT ?"""
    params.append(limit)
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _cluster_evidence_summary(conn, claim_id: int) -> dict:
    rows = conn.execute(
        """SELECT ce.relation, e.review_status, e.document_id, d.content_hash,
                  d.author, d.country_context, s.canonical_key AS source_key
           FROM claim_evidence ce
           JOIN evidence e ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
           JOIN search_document d ON d.id=e.document_id
           LEFT JOIN research_source s ON s.id=d.source_id
           WHERE ce.claim_id=? AND e.review_status <> 'rejected'""",
        (claim_id,),
    ).fetchall()
    support_docs: set[int] = set()
    contradiction_docs: set[int] = set()
    support_fingerprints: set[str] = set()
    duplicate_hash_docs: dict[str, set[int]] = defaultdict(set)
    support_sources: set[str] = set()
    support_authors: set[str] = set()
    support_countries: set[str] = set()
    unknown_country_docs: set[int] = set()
    pending_docs: set[int] = set()
    for row in rows:
        doc_id = row["document_id"]
        if row["relation"] == "supports" and row["review_status"] == "accepted":
            support_docs.add(doc_id)
            fingerprint = row["content_hash"] or f"document:{doc_id}"
            support_fingerprints.add(fingerprint)
            duplicate_hash_docs[fingerprint].add(doc_id)
            if row["source_key"]:
                support_sources.add(row["source_key"])
            if row["author"]:
                support_authors.add(row["author"].strip().casefold())
            if row["country_context"]:
                support_countries.add(row["country_context"].strip().upper())
            else:
                unknown_country_docs.add(doc_id)
        elif row["relation"] == "contradicts" and row["review_status"] == "accepted":
            contradiction_docs.add(doc_id)
        elif row["relation"] == "context" and row["review_status"] in {"candidate", "needs_review"}:
            pending_docs.add(doc_id)

    duplicate_extra_docs = sum(max(0, len(ids) - 1) for ids in duplicate_hash_docs.values())
    return {
        "support_document_count": len(support_docs),
        "support_content_fingerprint_count": len(support_fingerprints),
        "possible_duplicate_documents": duplicate_extra_docs,
        "contradiction_document_count": len(contradiction_docs),
        "support_source_domain_count": len(support_sources),
        "support_source_domains": sorted(support_sources),
        "support_known_author_count": len(support_authors),
        "support_known_countries": sorted(support_countries),
        "support_country_unknown_document_count": len(unknown_country_docs),
        "pending_context_document_count": len(pending_docs),
        "limitations": [
            "Documentos distintos não garantem amostras independentes; hashes repetidos podem indicar espelhos.",
            "Domínios e autores distintos são métricas de cobertura, não prova de independência.",
            "País desconhecido não é inferido por idioma, provedor ou domínio.",
            "Somente evidências accepted ligadas como supports/contradicts entram nas contagens correspondentes.",
        ],
    }

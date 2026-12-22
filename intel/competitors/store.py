"""Persistência de concorrentes, relações e fatos rastreados por evidências.

Esta camada nunca infere que uma empresa é concorrente nem que um atributo é
verdadeiro. Ela registra candidatos, relações e observações fornecidos pelo
usuário, sempre ligados à investigação e a evidências já coletadas.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from intel.db import transaction
from intel.competitors.identity import IdentityError, normalize_domain, normalize_name


CLASSIFICATIONS = frozenset({
    "direct", "indirect", "substitute", "adjacent", "current_alternative",
})
RELATION_STATUSES = frozenset({"candidate", "needs_review", "confirmed", "rejected"})
EVIDENCE_RELATIONS = frozenset({"supports", "contradicts", "context"})
FACT_ATTRIBUTES = frozenset({
    "target_audience", "value_proposition", "feature", "integration",
    "pricing_model", "pricing", "positioning", "distribution", "security",
    "deployment", "support", "limitation", "other",
})
FACT_STATUSES = frozenset({"candidate", "needs_review", "verified", "rejected"})
PAGE_TYPES = frozenset({
    "product", "feature", "solution", "pricing", "documentation",
    "editorial", "directory", "homepage", "unknown",
})
BUSINESS_FLOWS = frozenset({
    "accounts_payable", "accounts_receivable", "payment_reconciliation",
    "document_capture", "general_finance", "unknown",
})


class CompetitorError(ValueError):
    """Erro de validação ou persistência da inteligência competitiva."""


def _required(value, field: str, max_length: int = 2000) -> str:
    if not isinstance(value, str):
        raise CompetitorError(f"{field} precisa ser um texto.")
    value = value.strip()
    if not value or len(value) > max_length:
        raise CompetitorError(f"{field} precisa ter entre 1 e {max_length} caracteres.")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise CompetitorError(f"{field} contém caracteres de controle.")
    return value


def _choice(value, allowed, field):
    if value not in allowed:
        raise CompetitorError(
            f"{field} inválido. Valores aceitos: {', '.join(sorted(allowed))}."
        )
    return value


def _confidence(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise CompetitorError("confidence precisa estar entre 0 e 1.")
    return float(value)


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_investigation(conn, investigation_id):
    if isinstance(investigation_id, bool) or not isinstance(investigation_id, int) or investigation_id <= 0:
        raise CompetitorError("ID de investigação inválido.")
    if conn.execute("SELECT 1 FROM investigation WHERE id=?", (investigation_id,)).fetchone() is None:
        raise CompetitorError(f"Investigação não encontrada: #{investigation_id}.")


def _validate_evidence(conn, investigation_id, evidence_id):
    if isinstance(evidence_id, bool) or not isinstance(evidence_id, int) or evidence_id <= 0:
        raise CompetitorError("ID de evidência inválido.")
    row = conn.execute(
        """SELECT e.id, e.review_status, e.reviewed_version_id,
                  d.current_version_id, v.origin_version_hash, v.reviewed_version_hash,
                  v.current_version_hash, v.source_version_status, v.review_version_status
             FROM evidence e JOIN search_document d ON d.id=e.document_id
             JOIN evidence_source_version_status v ON v.evidence_id=e.id
            WHERE e.id=? AND e.investigation_id=?""",
        (evidence_id, investigation_id),
    ).fetchone()
    if row is None:
        raise CompetitorError(
            f"Evidência #{evidence_id} não pertence à investigação #{investigation_id}."
        )
    return row


def _add_alias(conn, competitor_id: int, alias: str) -> None:
    alias = _required(alias, "alias", 160)
    try:
        key = normalize_name(alias)
    except IdentityError as exc:
        raise CompetitorError(str(exc)) from exc
    conn.execute(
        "INSERT OR IGNORE INTO competitor_alias(competitor_id, alias, alias_key) VALUES (?, ?, ?)",
        (competitor_id, alias, key),
    )


def add_competitor(
    conn, *, investigation_id: int, name: str, domain: str | None = None,
    classification: str = "direct", confidence: float = 0.35, rationale: str = "",
) -> dict:
    """Cria/recupera a entidade global e a associa à investigação como candidata."""
    _validate_investigation(conn, investigation_id)
    name = _required(name, "name", 160)
    classification = _choice(classification, CLASSIFICATIONS, "classification")
    confidence = _confidence(confidence)
    rationale = rationale.strip() if isinstance(rationale, str) else ""
    try:
        name_key = normalize_name(name)
        normalized_domain = normalize_domain(domain)
    except IdentityError as exc:
        raise CompetitorError(str(exc)) from exc
    canonical_key = f"domain:{normalized_domain}" if normalized_domain else f"name:{name_key}"
    stamp = _stamp()

    try:
        with transaction(conn):
            entity = None
            if normalized_domain:
                entity = conn.execute(
                    "SELECT * FROM competitor WHERE primary_domain=?", (normalized_domain,)
                ).fetchone()
            if entity is None:
                entity = conn.execute(
                    "SELECT * FROM competitor WHERE canonical_key=?", (canonical_key,)
                ).fetchone()
            if entity is None and not normalized_domain:
                # Nome conhecido pode resolver para uma entidade que já recebeu domínio.
                matches = conn.execute(
                    """SELECT DISTINCT c.* FROM competitor c
                       JOIN competitor_alias a ON a.competitor_id=c.id
                       WHERE a.alias_key=? ORDER BY c.id LIMIT 2""",
                    (name_key,),
                ).fetchall()
                if len(matches) > 1:
                    raise CompetitorError(
                        "Este nome/alias é ambíguo entre empresas; informe o domínio para desambiguar."
                    )
                if matches:
                    entity = matches[0]
            if entity is None and normalized_domain:
                # Uma entidade criada antes sem domínio pode receber seu domínio
                # posteriormente, desde que não colida com outra identidade.
                entity = conn.execute(
                    "SELECT * FROM competitor WHERE canonical_key=?", (f"name:{name_key}",)
                ).fetchone()
                if entity is not None:
                    conn.execute(
                        "UPDATE competitor SET canonical_key=?, primary_domain=?, updated_at=? WHERE id=?",
                        (canonical_key, normalized_domain, stamp, entity["id"]),
                    )
                    entity = conn.execute("SELECT * FROM competitor WHERE id=?", (entity["id"],)).fetchone()
            if entity is None:
                cur = conn.execute(
                    "INSERT INTO competitor(canonical_key, name, primary_domain, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (canonical_key, name, normalized_domain, stamp, stamp),
                )
                competitor_id = cur.lastrowid
            else:
                competitor_id = entity["id"]
                if normalized_domain and entity["primary_domain"] not in (None, normalized_domain):
                    raise CompetitorError(
                        "A entidade já possui outro domínio principal; revise a identidade antes de mesclar."
                    )
                if normalized_domain and not entity["primary_domain"]:
                    conn.execute(
                        "UPDATE competitor SET primary_domain=?, canonical_key=?, updated_at=? WHERE id=?",
                        (normalized_domain, canonical_key, stamp, competitor_id),
                    )
            _add_alias(conn, competitor_id, name)
            conn.execute(
                """INSERT OR IGNORE INTO investigation_competitor
                   (investigation_id, competitor_id, classification, review_status,
                    confidence, rationale, created_at, updated_at)
                   VALUES (?, ?, ?, 'candidate', ?, ?, ?, ?)""",
                (investigation_id, competitor_id, classification, confidence, rationale, stamp, stamp),
            )
            relation = conn.execute(
                """SELECT * FROM investigation_competitor
                   WHERE investigation_id=? AND competitor_id=?""",
                (investigation_id, competitor_id),
            ).fetchone()
            entity = conn.execute("SELECT * FROM competitor WHERE id=?", (competitor_id,)).fetchone()
            return {"competitor": entity, "relation": relation}
    except sqlite3.IntegrityError as exc:
        raise CompetitorError(
            "Conflito de identidade: domínio ou chave canônica já pertence a outra empresa."
        ) from exc


def add_alias(conn, competitor_id: int, alias: str) -> bool:
    alias = _required(alias, "alias", 160)
    try:
        key = normalize_name(alias)
    except IdentityError as exc:
        raise CompetitorError(str(exc)) from exc
    with transaction(conn):
        if conn.execute("SELECT 1 FROM competitor WHERE id=?", (competitor_id,)).fetchone() is None:
            raise CompetitorError(f"Concorrente não encontrado: #{competitor_id}.")
        cur = conn.execute(
            "INSERT OR IGNORE INTO competitor_alias(competitor_id, alias, alias_key) VALUES (?, ?, ?)",
            (competitor_id, alias, key),
        )
        return cur.rowcount > 0


def add_relation_evidence(
    conn, *, investigation_id: int, competitor_id: int, evidence_id: int,
    relation: str = "supports", rationale: str = "",
) -> bool:
    relation = _choice(relation, EVIDENCE_RELATIONS, "relation")
    rationale = rationale.strip() if isinstance(rationale, str) else ""
    _validate_investigation(conn, investigation_id)
    with transaction(conn):
        _validate_evidence(conn, investigation_id, evidence_id)
        row = conn.execute(
            "SELECT id FROM investigation_competitor WHERE investigation_id=? AND competitor_id=?",
            (investigation_id, competitor_id),
        ).fetchone()
        if row is None:
            raise CompetitorError("O concorrente não está associado à investigação informada.")
        cur = conn.execute(
            """INSERT OR IGNORE INTO competitor_link_evidence
               (relation_id, investigation_id, evidence_id, relation, rationale)
               VALUES (?, ?, ?, ?, ?)""",
            (row["id"], investigation_id, evidence_id, relation, rationale),
        )
        return cur.rowcount > 0


def review_competitor(
    conn, *, investigation_id: int, competitor_id: int, status: str,
) -> None:
    status = _choice(status, RELATION_STATUSES, "status")
    stamp = _stamp()
    with transaction(conn):
        row = conn.execute(
            "SELECT id FROM investigation_competitor WHERE investigation_id=? AND competitor_id=?",
            (investigation_id, competitor_id),
        ).fetchone()
        if row is None:
            raise CompetitorError("O concorrente não está associado à investigação informada.")
        if status == "confirmed":
            accepted_support = conn.execute(
                """SELECT 1 FROM competitor_link_evidence cle
                   JOIN evidence e ON e.id=cle.evidence_id
                   WHERE cle.relation_id=? AND cle.investigation_id=?
                     AND cle.relation='supports' AND e.review_status='accepted'
                     AND e.reviewed_version_id=(SELECT current_version_id FROM search_document WHERE id=e.document_id)
                   LIMIT 1""",
                (row["id"], investigation_id),
            ).fetchone()
            if accepted_support is None:
                raise CompetitorError(
                    "Para confirmar, associe uma evidência de suporte já revisada como accepted."
                )
        conn.execute(
            "UPDATE investigation_competitor SET review_status=?, updated_at=? WHERE id=?",
            (status, stamp, row["id"]),
        )


def add_fact(
    conn, *, investigation_id: int, competitor_id: int, attribute: str,
    value: str, evidence_ids: list[int], amount: float | None = None,
    currency: str | None = None, billing_period: str | None = None,
    confidence: float = 0.5, notes: str = "",
) -> int:
    """Registra uma observação candidata com pelo menos uma evidência de suporte."""
    attribute = _choice(attribute, FACT_ATTRIBUTES, "attribute")
    value = _required(value, "value", 2000)
    confidence = _confidence(confidence)
    notes = notes.strip() if isinstance(notes, str) else ""
    _validate_investigation(conn, investigation_id)
    if not isinstance(evidence_ids, (list, tuple)) or not evidence_ids:
        raise CompetitorError("Informe ao menos uma evidência de suporte (--evidence).")
    evidence_ids = list(dict.fromkeys(evidence_ids))
    if amount is not None:
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
            raise CompetitorError("amount precisa ser um número maior ou igual a zero.")
        amount = float(amount)
        if not isinstance(currency, str) or len(currency.strip()) != 3 or not currency.strip().isalpha():
            raise CompetitorError("Informe uma moeda ISO de três letras junto com amount (ex.: BRL, USD).")
        currency = currency.strip().upper()
    elif currency not in (None, ""):
        raise CompetitorError("currency só pode ser informado quando amount também é informado.")
    if billing_period is not None:
        billing_period = _required(billing_period, "billing_period", 40).lower()
    stamp = _stamp()
    with transaction(conn):
        if conn.execute(
            "SELECT 1 FROM investigation_competitor WHERE investigation_id=? AND competitor_id=?",
            (investigation_id, competitor_id),
        ).fetchone() is None:
            raise CompetitorError("O concorrente não está associado à investigação informada.")
        seen_support = False
        for evidence_id in evidence_ids:
            _validate_evidence(conn, investigation_id, evidence_id)
            seen_support = True
        if not seen_support:
            raise CompetitorError("É necessária ao menos uma evidência de suporte.")
        cur = conn.execute(
            """INSERT INTO competitor_fact
               (investigation_id, competitor_id, attribute, value, amount, currency,
                billing_period, review_status, confidence, notes, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'candidate', ?, ?, ?, ?)""",
            (investigation_id, competitor_id, attribute, value, amount, currency,
             billing_period, confidence, notes, stamp, stamp),
        )
        fact_id = cur.lastrowid
        for evidence_id in evidence_ids:
            conn.execute(
                """INSERT OR IGNORE INTO competitor_fact_evidence
                   (fact_id, investigation_id, evidence_id, relation, rationale)
                   VALUES (?, ?, ?, 'supports', ?)""",
                (fact_id, investigation_id, evidence_id, notes),
            )
        return fact_id


def add_discovered_page(
    conn, *, investigation_id: int, opportunity_id: int, competitor_id: int,
    document_id: int, page_type: str, business_flow: str,
    identity_candidate: str, identity_basis: str, page_label: str = "",
    relevance_score: int = 0, rationale: str = "",
) -> int:
    """Registra interpretação provisória de uma página sem confundi-la com a empresa."""
    _validate_investigation(conn, investigation_id)
    page_type = _choice(page_type, PAGE_TYPES, "page_type")
    business_flow = _choice(business_flow, BUSINESS_FLOWS, "business_flow")
    identity_candidate = _required(identity_candidate, "identity_candidate", 160)
    identity_basis = _choice(identity_basis, {"title_brand_segment", "domain_label"}, "identity_basis")
    page_label = page_label.strip() if isinstance(page_label, str) else ""
    if len(page_label) > 300:
        raise CompetitorError("page_label pode ter no máximo 300 caracteres.")
    if isinstance(relevance_score, bool) or not isinstance(relevance_score, int) or relevance_score < 0:
        raise CompetitorError("relevance_score precisa ser um inteiro não negativo.")
    rationale = rationale.strip() if isinstance(rationale, str) else ""
    with transaction(conn):
        relation = conn.execute(
            "SELECT 1 FROM investigation_competitor WHERE investigation_id=? AND competitor_id=?",
            (investigation_id, competitor_id),
        ).fetchone()
        if relation is None:
            raise CompetitorError("O concorrente não está associado à investigação informada.")
        opportunity = conn.execute(
            "SELECT 1 FROM opportunity WHERE id=? AND investigation_id=?",
            (opportunity_id, investigation_id),
        ).fetchone()
        if opportunity is None:
            raise CompetitorError("A oportunidade não pertence à investigação informada.")
        if conn.execute("SELECT 1 FROM search_document WHERE id=?", (document_id,)).fetchone() is None:
            raise CompetitorError("Documento de origem não encontrado.")
        linked_evidence = conn.execute(
            """SELECT 1
                 FROM investigation_competitor ic
                 JOIN competitor_link_evidence cle
                   ON cle.relation_id=ic.id AND cle.investigation_id=ic.investigation_id
                 JOIN evidence e ON e.id=cle.evidence_id AND e.investigation_id=cle.investigation_id
                WHERE ic.investigation_id=? AND ic.competitor_id=?
                  AND e.document_id=? LIMIT 1""",
            (investigation_id, competitor_id, document_id),
        ).fetchone()
        if linked_evidence is None:
            raise CompetitorError("Associe uma evidência do mesmo documento ao concorrente antes de registrar a página.")
        conn.execute(
            """INSERT INTO competitor_page
               (investigation_id, opportunity_id, competitor_id, document_id,
                page_type, business_flow, identity_candidate, identity_basis,
                page_label, relevance_score, rationale)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(investigation_id, opportunity_id, competitor_id, document_id)
               DO UPDATE SET page_type=excluded.page_type,
                             business_flow=excluded.business_flow,
                             identity_candidate=excluded.identity_candidate,
                             identity_basis=excluded.identity_basis,
                             page_label=excluded.page_label,
                             relevance_score=MAX(competitor_page.relevance_score, excluded.relevance_score),
                             rationale=excluded.rationale,
                             updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')""",
            (investigation_id, opportunity_id, competitor_id, document_id,
             page_type, business_flow, identity_candidate, identity_basis,
             page_label, relevance_score, rationale),
        )
        row = conn.execute(
            """SELECT id FROM competitor_page
               WHERE investigation_id=? AND opportunity_id=? AND competitor_id=? AND document_id=?""",
            (investigation_id, opportunity_id, competitor_id, document_id),
        ).fetchone()
        return row["id"]


def add_fact_evidence(
    conn, *, fact_id: int, investigation_id: int, evidence_id: int,
    relation: str = "supports", rationale: str = "",
) -> bool:
    relation = _choice(relation, EVIDENCE_RELATIONS, "relation")
    _validate_evidence(conn, investigation_id, evidence_id)
    rationale = rationale.strip() if isinstance(rationale, str) else ""
    with transaction(conn):
        if conn.execute(
            "SELECT 1 FROM competitor_fact WHERE id=? AND investigation_id=?",
            (fact_id, investigation_id),
        ).fetchone() is None:
            raise CompetitorError("Fato não encontrado nesta investigação.")
        cur = conn.execute(
            """INSERT OR IGNORE INTO competitor_fact_evidence
               (fact_id, investigation_id, evidence_id, relation, rationale)
               VALUES (?, ?, ?, ?, ?)""",
            (fact_id, investigation_id, evidence_id, relation, rationale),
        )
        return cur.rowcount > 0


def review_fact(conn, *, investigation_id: int, fact_id: int, status: str) -> None:
    status = _choice(status, FACT_STATUSES, "status")
    stamp = _stamp()
    with transaction(conn):
        row = conn.execute(
            "SELECT id FROM competitor_fact WHERE id=? AND investigation_id=?",
            (fact_id, investigation_id),
        ).fetchone()
        if row is None:
            raise CompetitorError("Fato não encontrado nesta investigação.")
        if status == "verified":
            accepted_support = conn.execute(
                """SELECT 1 FROM competitor_fact_evidence cfe
                   JOIN evidence e ON e.id=cfe.evidence_id
                   WHERE cfe.fact_id=? AND cfe.investigation_id=?
                     AND cfe.relation='supports' AND e.review_status='accepted'
                     AND e.reviewed_version_id=(SELECT current_version_id FROM search_document WHERE id=e.document_id)
                   LIMIT 1""",
                (fact_id, investigation_id),
            ).fetchone()
            if accepted_support is None:
                raise CompetitorError(
                    "Para verificar, associe uma evidência de suporte já revisada como accepted."
                )
        conn.execute(
            "UPDATE competitor_fact SET review_status=?, updated_at=? WHERE id=?",
            (status, stamp, fact_id),
        )


def list_competitors(conn, investigation_id: int, *, include_rejected: bool = False):
    _validate_investigation(conn, investigation_id)
    sql = """SELECT ic.*, c.name, c.primary_domain, c.canonical_key
             FROM investigation_competitor ic JOIN competitor c ON c.id=ic.competitor_id
             WHERE ic.investigation_id=?"""
    if not include_rejected:
        sql += " AND ic.review_status <> 'rejected'"
    sql += " ORDER BY c.name COLLATE NOCASE, c.id"
    return conn.execute(sql, (investigation_id,)).fetchall()


def get_competitor(conn, investigation_id: int, competitor_id: int):
    _validate_investigation(conn, investigation_id)
    relation = conn.execute(
        """SELECT ic.*, c.name, c.primary_domain, c.canonical_key, c.created_at AS entity_created_at
           FROM investigation_competitor ic JOIN competitor c ON c.id=ic.competitor_id
           WHERE ic.investigation_id=? AND ic.competitor_id=?""",
        (investigation_id, competitor_id),
    ).fetchone()
    if relation is None:
        return None
    aliases = conn.execute(
        "SELECT alias FROM competitor_alias WHERE competitor_id=? ORDER BY alias COLLATE NOCASE",
        (competitor_id,),
    ).fetchall()
    evidence = conn.execute(
        """SELECT cle.relation, cle.rationale, e.id AS evidence_id,
                  e.review_status AS evidence_status, e.evidence_type, e.excerpt,
                  d.title, d.url, d.published_at, s.name AS source_name,
                  v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                  v.source_version_status, v.review_version_status
           FROM competitor_link_evidence cle
           JOIN evidence e ON e.id=cle.evidence_id
           JOIN search_document d ON d.id=e.document_id
           JOIN evidence_source_version_status v ON v.evidence_id=e.id
           LEFT JOIN research_source s ON s.id=d.source_id
           WHERE cle.relation_id=? AND cle.investigation_id=?
           ORDER BY e.id, cle.relation""",
        (relation["id"], investigation_id),
    ).fetchall()
    facts = list_facts(conn, investigation_id, competitor_id)
    pages = list_discovered_pages(conn, investigation_id, competitor_id)
    return {
        "relation": relation, "aliases": aliases, "evidence": evidence,
        "facts": facts, "pages": pages,
    }


def list_discovered_pages(conn, investigation_id: int, competitor_id: int):
    rows = conn.execute(
        """SELECT cp.*, o.title AS opportunity_title,
                  d.title AS document_title, d.url, d.current_version_id AS current_source_version_id,
                  (SELECT version_hash FROM search_document_version v WHERE v.id=d.current_version_id) AS current_version_hash,
                  (SELECT COUNT(DISTINCT cle.evidence_id)
                     FROM investigation_competitor ic
                     JOIN competitor_link_evidence cle
                       ON cle.relation_id=ic.id AND cle.investigation_id=ic.investigation_id
                     JOIN evidence e ON e.id=cle.evidence_id AND e.investigation_id=cle.investigation_id
                    WHERE ic.investigation_id=cp.investigation_id
                      AND ic.competitor_id=cp.competitor_id
                      AND e.document_id=cp.document_id) AS evidence_count
             FROM competitor_page cp
             JOIN opportunity o
               ON o.id=cp.opportunity_id AND o.investigation_id=cp.investigation_id
             JOIN search_document d ON d.id=cp.document_id
            WHERE cp.investigation_id=? AND cp.competitor_id=?
            ORDER BY o.title COLLATE NOCASE, cp.relevance_score DESC, cp.id""",
        (investigation_id, competitor_id),
    ).fetchall()
    return [dict(row) for row in rows]


def list_facts(conn, investigation_id: int, competitor_id: int):
    rows = conn.execute(
        """SELECT * FROM competitor_fact
           WHERE investigation_id=? AND competitor_id=?
           ORDER BY attribute, created_at, id""",
        (investigation_id, competitor_id),
    ).fetchall()
    result = []
    for row in rows:
        evidence = conn.execute(
            """SELECT cfe.relation, cfe.rationale, e.id AS evidence_id,
                      e.review_status AS evidence_status, e.excerpt,
                      d.title, d.url, d.published_at, s.name AS source_name,
                      v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                      v.source_version_status, v.review_version_status
               FROM competitor_fact_evidence cfe
               JOIN evidence e ON e.id=cfe.evidence_id
               JOIN search_document d ON d.id=e.document_id
               JOIN evidence_source_version_status v ON v.evidence_id=e.id
               LEFT JOIN research_source s ON s.id=d.source_id
               WHERE cfe.fact_id=? AND cfe.investigation_id=?
               ORDER BY e.id, cfe.relation""",
            (row["id"], investigation_id),
        ).fetchall()
        item = dict(row)
        item["evidence"] = evidence
        result.append(item)
    return result

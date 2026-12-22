"""Avaliação competitiva delimitada e revisão adversarial de oportunidades.

O módulo reutiliza concorrentes, fatos e evidências existentes. Ausência de fato
não é convertida em ausência de funcionalidade; coverage_unknown registra
explicitamente falta de cobertura documental.
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import datetime, timezone

from intel.db import transaction

GAP_TYPES = frozenset({"documented_limitation", "unmet_need", "coverage_unknown"})
GAP_STATUSES = frozenset({"candidate", "needs_review", "accepted", "reviewed_unknown", "rejected"})
GAP_EVIDENCE_RELATIONS = frozenset({"supports", "contradicts", "context"})
ADVERSARIAL_STATUSES = frozenset({"draft", "needs_review", "reviewed"})
ADVERSARIAL_FIELDS = {
    "alternative_explanations": 2500,
    "counterevidence_sought": 2500,
    "risks": 2500,
    "dependencies": 2500,
    "abandonment_conditions": 2500,
}


class CompetitiveError(ValueError):
    """Erro de validação da avaliação competitiva/adversarial."""


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _required(value, field: str, limit: int = 2000) -> str:
    if not isinstance(value, str):
        raise CompetitiveError(f"{field} precisa ser texto.")
    value = value.strip()
    if not value or len(value) > limit:
        raise CompetitiveError(f"{field} precisa ter entre 1 e {limit} caracteres.")
    if any(unicodedata.category(ch).startswith("C") and ch not in "\n\t" for ch in value):
        raise CompetitiveError(f"{field} contém caracteres de controle.")
    return value


def _optional(value, field: str, limit: int = 2000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise CompetitiveError(f"{field} precisa ser texto com até {limit} caracteres.")
    if any(unicodedata.category(ch).startswith("C") and ch not in "\n\t" for ch in value):
        raise CompetitiveError(f"{field} contém caracteres de controle.")
    return value.strip()


def _positive_id(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CompetitiveError(f"{field} deve ser um inteiro positivo.")
    return value


def _choice(value, allowed, field: str) -> str:
    if value not in allowed:
        raise CompetitiveError(f"{field} inválido. Valores: {', '.join(sorted(allowed))}.")
    return value


def _validate_opportunity(conn, investigation_id: int, opportunity_id: int):
    _positive_id(investigation_id, "investigation_id")
    _positive_id(opportunity_id, "opportunity_id")
    row = conn.execute(
        "SELECT id FROM opportunity WHERE id=? AND investigation_id=?",
        (opportunity_id, investigation_id),
    ).fetchone()
    if row is None:
        raise CompetitiveError(f"Oportunidade #{opportunity_id} não encontrada nesta investigação.")


def _validate_competitor(conn, investigation_id: int, competitor_id: int):
    _positive_id(competitor_id, "competitor_id")
    row = conn.execute(
        """SELECT ic.competitor_id, ic.review_status, c.name
             FROM investigation_competitor ic
             JOIN competitor c ON c.id=ic.competitor_id
            WHERE ic.investigation_id=? AND ic.competitor_id=?""",
        (investigation_id, competitor_id),
    ).fetchone()
    if row is None:
        raise CompetitiveError(f"Concorrente #{competitor_id} não está associado à investigação #{investigation_id}.")
    if row["review_status"] == "rejected":
        raise CompetitiveError("Não é possível avaliar um concorrente rejeitado.")
    return row


def _validate_evidence(conn, investigation_id: int, evidence_id: int, relation: str):
    _positive_id(evidence_id, "evidence_id")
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
        raise CompetitiveError(f"Evidência #{evidence_id} não pertence à investigação #{investigation_id}.")
    if row["review_status"] == "rejected":
        raise CompetitiveError("Evidência rejeitada não pode ser associada.")
    if relation in {"supports", "contradicts"} and (
        row["review_status"] != "accepted"
        or row["reviewed_version_id"] is None
        or row["reviewed_version_id"] != row["current_version_id"]
    ):
        raise CompetitiveError(
            "supports/contradicts exigem evidência accepted após conferência da versão atual; "
            "use context para material ainda em revisão."
        )
    return row


def _gap_row(conn, investigation_id: int, gap_id: int):
    row = conn.execute(
        """SELECT g.*, o.title AS opportunity_title, c.name AS competitor_name,
                  ic.classification AS competitor_classification,
                  ic.review_status AS competitor_status,
                  cf.attribute AS fact_attribute, cf.value AS fact_value,
                  cf.review_status AS fact_status
             FROM opportunity_competitor_gap g
             JOIN opportunity o ON o.id=g.opportunity_id AND o.investigation_id=g.investigation_id
             JOIN investigation_competitor ic
               ON ic.investigation_id=g.investigation_id AND ic.competitor_id=g.competitor_id
             JOIN competitor c ON c.id=ic.competitor_id
             LEFT JOIN competitor_fact cf
               ON cf.id=g.competitor_fact_id AND cf.investigation_id=g.investigation_id
            WHERE g.id=? AND g.investigation_id=?""",
        (gap_id, investigation_id),
    ).fetchone()
    if row is None:
        raise CompetitiveError(f"Avaliação competitiva #{gap_id} não encontrada nesta investigação.")
    return dict(row)


def _gap_evidence(conn, investigation_id: int, gap_id: int):
    rows = conn.execute(
        """SELECT ge.relation, ge.rationale, e.id AS evidence_id,
                  e.review_status AS evidence_status, e.content_kind, e.context_scope,
                  e.excerpt, d.id AS document_id, d.title, d.url, d.published_at,
                  d.author, d.content_hash, s.name AS source_name,
                  v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                  v.source_version_status, v.review_version_status
             FROM opportunity_gap_evidence ge
             JOIN evidence e ON e.id=ge.evidence_id AND e.investigation_id=ge.investigation_id
             JOIN search_document d ON d.id=e.document_id
             JOIN evidence_source_version_status v ON v.evidence_id=e.id
             LEFT JOIN research_source s ON s.id=d.source_id
            WHERE ge.gap_id=? AND ge.investigation_id=?
            ORDER BY e.id, ge.relation""",
        (gap_id, investigation_id),
    ).fetchall()
    return [dict(row) for row in rows]


def _gap_fact_evidence(conn, investigation_id: int, fact_id: int | None):
    if fact_id is None:
        return []
    rows = conn.execute(
        """SELECT cfe.relation, cfe.rationale, e.id AS evidence_id,
                  e.review_status AS evidence_status, e.excerpt,
                  d.id AS document_id, d.title, d.url, d.published_at,
                  d.author, d.content_hash, s.name AS source_name,
                  v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                  v.source_version_status, v.review_version_status
             FROM competitor_fact_evidence cfe
             JOIN evidence e ON e.id=cfe.evidence_id AND e.investigation_id=cfe.investigation_id
             JOIN search_document d ON d.id=e.document_id
             JOIN evidence_source_version_status v ON v.evidence_id=e.id
             LEFT JOIN research_source s ON s.id=d.source_id
            WHERE cfe.fact_id=? AND cfe.investigation_id=?
            ORDER BY e.id, cfe.relation""",
        (fact_id, investigation_id),
    ).fetchall()
    return [dict(row) for row in rows]


def _gap_snapshot(conn, investigation_id: int, gap_id: int) -> dict:
    row = _gap_row(conn, investigation_id, gap_id)
    row["evidence"] = _gap_evidence(conn, investigation_id, gap_id)
    row["fact_evidence"] = _gap_fact_evidence(conn, investigation_id, row["competitor_fact_id"])
    return row


def _gap_event(
    conn, *, investigation_id: int, gap_id: int, event_type: str,
    previous_status: str | None = None, new_status: str | None = None,
    reason: str = "", actor: str = "local_user",
):
    snapshot = _gap_snapshot(conn, investigation_id, gap_id)
    conn.execute(
        """INSERT INTO opportunity_competitor_gap_event
           (gap_id, investigation_id, event_type, previous_status, new_status,
            snapshot_json, reason, actor)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (gap_id, investigation_id, event_type, previous_status, new_status,
         json.dumps(snapshot, ensure_ascii=False, sort_keys=True), reason, actor),
    )


def create_competitor_gap(
    conn, *, investigation_id: int, opportunity_id: int, competitor_id: int,
    gap_type: str, scope: str, statement: str, competitor_fact_id: int | None = None,
    rationale: str = "", actor: str = "local_user",
) -> tuple[int, bool]:
    _validate_opportunity(conn, investigation_id, opportunity_id)
    _validate_competitor(conn, investigation_id, competitor_id)
    gap_type = _choice(gap_type, GAP_TYPES, "gap_type")
    scope = _required(scope, "scope", 800)
    statement = _required(statement, "statement", 2500)
    rationale = _optional(rationale, "rationale", 1800)
    actor = _required(actor, "actor", 120)

    if gap_type == "documented_limitation":
        if competitor_fact_id is None:
            raise CompetitiveError("documented_limitation exige --fact-id de um fato limitation já verificado.")
        _positive_id(competitor_fact_id, "competitor_fact_id")
        fact = conn.execute(
            """SELECT * FROM competitor_fact
                WHERE id=? AND investigation_id=? AND competitor_id=?""",
            (competitor_fact_id, investigation_id, competitor_id),
        ).fetchone()
        if fact is None or fact["attribute"] != "limitation":
            raise CompetitiveError("O fato informado não é uma limitação deste concorrente nesta investigação.")
        if fact["review_status"] != "verified":
            raise CompetitiveError("A limitação precisa estar verified antes de ser vinculada.")
    elif competitor_fact_id is not None:
        raise CompetitiveError("--fact-id só é permitido para documented_limitation.")

    with transaction(conn):
        existing = conn.execute(
            """SELECT id, statement FROM opportunity_competitor_gap
                WHERE investigation_id=? AND opportunity_id=? AND competitor_id=?
                  AND gap_type=? AND lower(scope)=lower(?)""",
            (investigation_id, opportunity_id, competitor_id, gap_type, scope),
        ).fetchone()
        if existing:
            if existing["statement"].casefold() == statement.casefold():
                return existing["id"], False
            raise CompetitiveError("Já existe uma avaliação deste tipo para o mesmo concorrente e escopo; use a atualização.")
        cur = conn.execute(
            """INSERT INTO opportunity_competitor_gap
               (investigation_id, opportunity_id, competitor_id, competitor_fact_id,
                gap_type, scope, statement, rationale)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (investigation_id, opportunity_id, competitor_id, competitor_fact_id,
             gap_type, scope, statement, rationale),
        )
        gap_id = cur.lastrowid
        _gap_event(
            conn, investigation_id=investigation_id, gap_id=gap_id,
            event_type="created", new_status="candidate",
            reason="Avaliação competitiva criada como hipótese/revisão.", actor=actor,
        )
        return gap_id, True


def list_competitor_gaps(conn, investigation_id: int, opportunity_id: int) -> list[dict]:
    _validate_opportunity(conn, investigation_id, opportunity_id)
    rows = conn.execute(
        """SELECT g.*, c.name AS competitor_name, c.primary_domain,
                  ic.classification AS competitor_classification,
                  ic.review_status AS competitor_status,
                  cf.value AS fact_value, cf.review_status AS fact_status,
                  (SELECT COUNT(*) FROM opportunity_gap_evidence ge
                    WHERE ge.gap_id=g.id AND ge.relation='supports') AS support_evidence_count,
                  (SELECT COUNT(*) FROM opportunity_gap_evidence ge
                    WHERE ge.gap_id=g.id AND ge.relation='contradicts') AS contradiction_evidence_count
             FROM opportunity_competitor_gap g
             JOIN investigation_competitor ic
               ON ic.investigation_id=g.investigation_id AND ic.competitor_id=g.competitor_id
             JOIN competitor c ON c.id=g.competitor_id
             LEFT JOIN competitor_fact cf
               ON cf.id=g.competitor_fact_id AND cf.investigation_id=g.investigation_id
            WHERE g.investigation_id=? AND g.opportunity_id=?
            ORDER BY c.name COLLATE NOCASE, g.id""",
        (investigation_id, opportunity_id),
    ).fetchall()
    return [dict(row) for row in rows]


def get_competitor_gap(conn, investigation_id: int, gap_id: int) -> dict:
    _positive_id(investigation_id, "investigation_id")
    _positive_id(gap_id, "gap_id")
    result = _gap_snapshot(conn, investigation_id, gap_id)
    events = conn.execute(
        """SELECT event_type, previous_status, new_status, snapshot_json,
                  reason, actor, created_at
             FROM opportunity_competitor_gap_event
            WHERE gap_id=? AND investigation_id=? ORDER BY id""",
        (gap_id, investigation_id),
    ).fetchall()
    result["history"] = []
    for event in events:
        item = dict(event)
        try:
            item["snapshot"] = json.loads(item.pop("snapshot_json"))
        except (TypeError, json.JSONDecodeError):
            item["snapshot"] = {}
        result["history"].append(item)
    return result


def update_competitor_gap(
    conn, *, investigation_id: int, gap_id: int, changes: dict,
    reason: str = "", actor: str = "local_user",
) -> bool:
    allowed = {"scope", "statement", "rationale"}
    if not isinstance(changes, dict) or not changes:
        raise CompetitiveError("Informe pelo menos um campo para atualizar.")
    if set(changes) - allowed:
        raise CompetitiveError("Campos permitidos: scope, statement e rationale.")
    normalized = {}
    for field, value in changes.items():
        normalized[field] = (
            _required(value, field, 800 if field == "scope" else 2500)
            if field != "rationale" else _optional(value, field, 1800)
        )
    reason = _optional(reason, "reason", 1200)
    actor = _required(actor, "actor", 120)
    with transaction(conn):
        row = conn.execute(
            "SELECT * FROM opportunity_competitor_gap WHERE id=? AND investigation_id=?",
            (gap_id, investigation_id),
        ).fetchone()
        if row is None:
            raise CompetitiveError(f"Avaliação competitiva #{gap_id} não encontrada nesta investigação.")
        changed = [field for field, value in normalized.items() if row[field] != value]
        if not changed:
            return False
        assignments = ", ".join(f"{field}=?" for field in changed)
        conn.execute(
            f"UPDATE opportunity_competitor_gap SET {assignments}, updated_at=? WHERE id=? AND investigation_id=?",
            (*[normalized[field] for field in changed], _stamp(), gap_id, investigation_id),
        )
        current = conn.execute(
            "SELECT review_status FROM opportunity_competitor_gap WHERE id=? AND investigation_id=?",
            (gap_id, investigation_id),
        ).fetchone()["review_status"]
        if current == "accepted":
            conn.execute(
                "UPDATE opportunity_competitor_gap SET review_status='needs_review', review_reason='Escopo ou formulação alterados.' WHERE id=? AND investigation_id=?",
                (gap_id, investigation_id),
            )
            current = "needs_review"
        _gap_event(
            conn, investigation_id=investigation_id, gap_id=gap_id,
            event_type="updated", previous_status=row["review_status"], new_status=current,
            reason=reason, actor=actor,
        )
        return True


def add_gap_evidence(
    conn, *, investigation_id: int, gap_id: int, evidence_id: int,
    relation: str, rationale: str = "", actor: str = "local_user",
) -> bool:
    relation = _choice(relation, GAP_EVIDENCE_RELATIONS, "relation")
    rationale = _optional(rationale, "rationale", 1200)
    actor = _required(actor, "actor", 120)
    _validate_evidence(conn, investigation_id, evidence_id, relation)
    with transaction(conn):
        if conn.execute(
            "SELECT 1 FROM opportunity_competitor_gap WHERE id=? AND investigation_id=?",
            (gap_id, investigation_id),
        ).fetchone() is None:
            raise CompetitiveError(f"Avaliação competitiva #{gap_id} não encontrada nesta investigação.")
        cur = conn.execute(
            """INSERT OR IGNORE INTO opportunity_gap_evidence
               (gap_id, investigation_id, evidence_id, relation, rationale)
               VALUES (?, ?, ?, ?, ?)""",
            (gap_id, investigation_id, evidence_id, relation, rationale),
        )
        created = cur.rowcount > 0
        if created:
            gap = conn.execute(
                "SELECT review_status FROM opportunity_competitor_gap WHERE id=? AND investigation_id=?",
                (gap_id, investigation_id),
            ).fetchone()
            _gap_event(
                conn, investigation_id=investigation_id, gap_id=gap_id,
                event_type="evidence_added", previous_status=gap["review_status"],
                new_status=gap["review_status"],
                reason=f"Evidência #{evidence_id} associada como {relation}.", actor=actor,
            )
        return created


def review_competitor_gap(
    conn, *, investigation_id: int, gap_id: int, status: str,
    reason: str, reviewer: str = "local_user",
) -> bool:
    status = _choice(status, GAP_STATUSES, "status")
    reason = _required(reason, "reason", 1600) if status in {"accepted", "reviewed_unknown", "rejected"} else _optional(reason, "reason", 1600)
    reviewer = _required(reviewer, "reviewer", 120)
    with transaction(conn):
        row = conn.execute(
            """SELECT g.*, ic.review_status AS competitor_status
                 FROM opportunity_competitor_gap g
                 JOIN investigation_competitor ic
                   ON ic.investigation_id=g.investigation_id AND ic.competitor_id=g.competitor_id
                WHERE g.id=? AND g.investigation_id=?""",
            (gap_id, investigation_id),
        ).fetchone()
        if row is None:
            raise CompetitiveError(f"Avaliação competitiva #{gap_id} não encontrada nesta investigação.")
        gap_type = row["gap_type"]
        if status == "accepted" and gap_type == "coverage_unknown":
            raise CompetitiveError("coverage_unknown não pode ser aceito como lacuna; use reviewed_unknown.")
        if status == "reviewed_unknown" and gap_type != "coverage_unknown":
            raise CompetitiveError("reviewed_unknown só é permitido para coverage_unknown.")
        if status in {"accepted", "reviewed_unknown"} and row["competitor_status"] != "confirmed":
            raise CompetitiveError("Confirme a identidade/relação do concorrente antes desta revisão.")
        if status == "accepted" and gap_type == "documented_limitation":
            fact = conn.execute(
                "SELECT attribute, review_status, competitor_id FROM competitor_fact WHERE id=? AND investigation_id=?",
                (row["competitor_fact_id"], investigation_id),
            ).fetchone()
            if fact is None or fact["attribute"] != "limitation" or fact["review_status"] != "verified" or fact["competitor_id"] != row["competitor_id"]:
                raise CompetitiveError("A limitação competitiva precisa apontar para um fato verified do mesmo concorrente.")
        if status == "accepted" and gap_type == "unmet_need":
            support = conn.execute(
                """SELECT 1 FROM opportunity_cluster oc
                   JOIN problem_cluster pc ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
                   JOIN claim_evidence ce ON ce.claim_id=pc.claim_id AND ce.investigation_id=pc.investigation_id
                   JOIN evidence e ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                   WHERE oc.opportunity_id=? AND oc.investigation_id=?
                     AND ce.relation='supports' AND e.review_status='accepted'
                     AND e.reviewed_version_id=(SELECT current_version_id FROM search_document WHERE id=e.document_id)
                   LIMIT 1""",
                (row["opportunity_id"], investigation_id),
            ).fetchone()
            if support is None:
                raise CompetitiveError("Necessidade não atendida exige ao menos um suporte accepted em um cluster da oportunidade.")
        previous = row["review_status"]
        if previous == status and row["review_reason"] == reason and row["reviewer"] == reviewer:
            return False
        try:
            conn.execute(
                """UPDATE opportunity_competitor_gap
                   SET review_status=?, review_reason=?, reviewer=?, updated_at=?
                   WHERE id=? AND investigation_id=?""",
                (status, reason, reviewer, _stamp(), gap_id, investigation_id),
            )
        except sqlite3.IntegrityError as exc:
            raise CompetitiveError(str(exc)) from exc
        _gap_event(
            conn, investigation_id=investigation_id, gap_id=gap_id,
            event_type="reviewed", previous_status=previous, new_status=status,
            reason=reason, actor=reviewer,
        )
        return True


def _adversarial_snapshot(conn, investigation_id: int, opportunity_id: int):
    row = conn.execute(
        """SELECT * FROM opportunity_adversarial_review
            WHERE opportunity_id=? AND investigation_id=?""",
        (opportunity_id, investigation_id),
    ).fetchone()
    return dict(row) if row else None


def _adversarial_event(
    conn, *, review_id: int, event_type: str, previous_status: str | None,
    new_status: str | None, changed_fields=(), reason: str = "", actor: str = "local_user",
):
    snapshot = conn.execute(
        "SELECT * FROM opportunity_adversarial_review WHERE id=?", (review_id,)
    ).fetchone()
    conn.execute(
        """INSERT INTO opportunity_adversarial_event
           (review_id, event_type, previous_status, new_status, changed_fields_json,
            snapshot_json, reason, actor)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (review_id, event_type, previous_status, new_status,
         json.dumps(sorted(set(changed_fields)), ensure_ascii=False),
         json.dumps(dict(snapshot), ensure_ascii=False, sort_keys=True), reason, actor),
    )


def set_adversarial_review(
    conn, *, investigation_id: int, opportunity_id: int, changes: dict,
    reason: str = "", actor: str = "local_user",
) -> bool:
    _validate_opportunity(conn, investigation_id, opportunity_id)
    if not isinstance(changes, dict) or not changes:
        raise CompetitiveError("Informe ao menos um campo da análise adversarial.")
    if set(changes) - set(ADVERSARIAL_FIELDS):
        raise CompetitiveError("Campo adversarial desconhecido.")
    normalized = {
        field: _optional(value, field, ADVERSARIAL_FIELDS[field])
        for field, value in changes.items()
    }
    reason = _optional(reason, "reason", 1200)
    actor = _required(actor, "actor", 120)
    with transaction(conn):
        row = conn.execute(
            "SELECT * FROM opportunity_adversarial_review WHERE opportunity_id=? AND investigation_id=?",
            (opportunity_id, investigation_id),
        ).fetchone()
        if row is None:
            cur = conn.execute(
                """INSERT INTO opportunity_adversarial_review
                   (investigation_id, opportunity_id) VALUES (?, ?)""",
                (investigation_id, opportunity_id),
            )
            review_id = cur.lastrowid
            previous = None
            old_status = None
        else:
            review_id = row["id"]
            previous = row
            old_status = row["review_status"]
        if previous is None:
            changed = list(normalized)
            if not changed:
                return False
        else:
            changed = [field for field, value in normalized.items() if previous[field] != value]
            if not changed:
                return False
        assignments = ", ".join(f"{field}=?" for field in changed)
        values = [normalized[field] for field in changed]
        status = old_status or "draft"
        review_reason = reason
        if status == "reviewed":
            status = "needs_review"
            review_reason = "Campos alterados após a revisão; nova revisão necessária."
            assignments += ", review_status=? , review_reason=?"
            values.extend([status, review_reason])
        conn.execute(
            f"UPDATE opportunity_adversarial_review SET {assignments}, updated_at=? WHERE id=?",
            (*values, _stamp(), review_id),
        )
        _adversarial_event(
            conn, review_id=review_id, event_type="created" if previous is None else "updated",
            previous_status=old_status, new_status=status, changed_fields=changed,
            reason=reason, actor=actor,
        )
        return True


def review_adversarial_review(
    conn, *, investigation_id: int, opportunity_id: int, status: str,
    reason: str = "", reviewer: str = "local_user",
) -> bool:
    status = _choice(status, ADVERSARIAL_STATUSES, "status")
    reason = _required(reason, "reason", 1600) if status == "reviewed" else _optional(reason, "reason", 1600)
    reviewer = _required(reviewer, "reviewer", 120)
    with transaction(conn):
        row = conn.execute(
            "SELECT * FROM opportunity_adversarial_review WHERE opportunity_id=? AND investigation_id=?",
            (opportunity_id, investigation_id),
        ).fetchone()
        if row is None:
            raise CompetitiveError("Análise adversarial ainda não cadastrada; use adversarial set primeiro.")
        if status == "reviewed":
            missing = [field for field in ADVERSARIAL_FIELDS if not row[field].strip()]
            if missing:
                raise CompetitiveError("Para marcar reviewed, preencha: " + ", ".join(missing) + ".")
        previous = row["review_status"]
        if previous == status and row["review_reason"] == reason and row["reviewer"] == reviewer:
            return False
        conn.execute(
            """UPDATE opportunity_adversarial_review
               SET review_status=?, review_reason=?, reviewer=?, updated_at=? WHERE id=?""",
            (status, reason, reviewer, _stamp(), row["id"]),
        )
        _adversarial_event(
            conn, review_id=row["id"], event_type="reviewed",
            previous_status=previous, new_status=status, reason=reason, actor=reviewer,
        )
        return True


def get_adversarial_review(conn, investigation_id: int, opportunity_id: int) -> dict | None:
    _validate_opportunity(conn, investigation_id, opportunity_id)
    row = conn.execute(
        "SELECT * FROM opportunity_adversarial_review WHERE opportunity_id=? AND investigation_id=?",
        (opportunity_id, investigation_id),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["history"] = []
    for event in conn.execute(
        """SELECT event_type, previous_status, new_status, changed_fields_json,
                  snapshot_json, reason, actor, created_at
             FROM opportunity_adversarial_event WHERE review_id=? ORDER BY id""",
        (row["id"],),
    ).fetchall():
        item = dict(event)
        try:
            item["changed_fields"] = json.loads(item.pop("changed_fields_json"))
            item["snapshot"] = json.loads(item.pop("snapshot_json"))
        except (TypeError, json.JSONDecodeError):
            item["changed_fields"] = []
            item["snapshot"] = {}
        result["history"].append(item)
    return result

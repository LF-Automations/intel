"""Persistência de hipóteses de oportunidade, sem duplicar a cadeia de evidências.

Cada oportunidade possui uma conclusão canônica do tipo ``opportunity`` e uma
ou mais ligações a clusters. As evidências continuam ligadas às claims dos
clusters por ``claim_evidence``.
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata

from intel.db import transaction
from intel.problems import store as problem_store

OPPORTUNITY_STATUSES = frozenset({
    "draft", "needs_research", "ready_for_validation", "rejected", "archived",
})
CLUSTER_RELATIONS = frozenset({"related_problem", "adjacent_problem"})

# Os nomes aqui são contratos internos e também os nomes persistidos no SQLite.
TEXT_LIMITS = {
    "title": 160,
    "buyer_hypothesis": 1200,
    "user_hypothesis": 1200,
    "workflow_context_hypothesis": 2000,
    "current_alternatives_hypothesis": 2000,
    "solution_hypothesis": 2000,
    "value_proposition_hypothesis": 1600,
    "monetization_hypothesis": 1200,
    "geography_hypothesis": 1000,
    "key_assumptions": 2500,
    "open_questions": 2500,
    "constraints": 2000,
    "notes": 3000,
}
UPDATE_FIELDS = frozenset(TEXT_LIMITS) | {"statement"}
READY_FIELDS = (
    "buyer_hypothesis",
    "current_alternatives_hypothesis",
    "solution_hypothesis",
    "value_proposition_hypothesis",
    "key_assumptions",
    "open_questions",
)


class OpportunityError(ValueError):
    """Erro de validação ou persistência de oportunidades."""


def _required(value, field: str, max_length: int = 2000) -> str:
    if not isinstance(value, str):
        raise OpportunityError(f"{field} precisa ser um texto.")
    value = value.strip()
    if not value or len(value) > max_length:
        raise OpportunityError(f"{field} precisa ter entre 1 e {max_length} caracteres.")
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        raise OpportunityError(f"{field} contém caracteres de controle.")
    return value


def _optional(value, field: str, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise OpportunityError(f"{field} precisa ser texto com até {max_length} caracteres.")
    if any(unicodedata.category(ch).startswith("C") and ch not in "\n\t" for ch in value):
        raise OpportunityError(f"{field} contém caracteres de controle.")
    return value.strip()


def _positive_id(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise OpportunityError(f"{field} deve ser um inteiro positivo.")
    return value


def _investigation(conn, investigation_id: int) -> None:
    _positive_id(investigation_id, "investigation_id")
    if conn.execute("SELECT 1 FROM investigation WHERE id=?", (investigation_id,)).fetchone() is None:
        raise OpportunityError(f"Investigação não encontrada: #{investigation_id}.")


def _snapshot(conn, opportunity_id: int, investigation_id: int) -> dict:
    row = conn.execute(
        """SELECT o.*, c.text AS statement, c.status AS conclusion_status
           FROM opportunity o JOIN conclusion c
             ON c.id=o.conclusion_id AND c.investigation_id=o.investigation_id
           WHERE o.id=? AND o.investigation_id=?""",
        (opportunity_id, investigation_id),
    ).fetchone()
    if row is None:
        raise OpportunityError(f"Oportunidade #{opportunity_id} não encontrada nesta investigação.")
    snapshot = dict(row)
    snapshot["clusters"] = [dict(item) for item in conn.execute(
        """SELECT oc.cluster_id, oc.relation, oc.rationale, pc.label,
                  pc.review_status AS cluster_status, pc.claim_id
           FROM opportunity_cluster oc
           JOIN problem_cluster pc
             ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
           WHERE oc.opportunity_id=? AND oc.investigation_id=?
           ORDER BY CASE oc.relation WHEN 'primary_problem' THEN 0 ELSE 1 END,
                    oc.cluster_id""",
        (opportunity_id, investigation_id),
    ).fetchall()]
    return snapshot


def _event(
    conn, *, opportunity_id: int, investigation_id: int, event_type: str,
    previous_status: str | None = None, new_status: str | None = None,
    changed_fields=(), reason: str = "", actor: str = "local_user",
) -> None:
    snapshot = _snapshot(conn, opportunity_id, investigation_id)
    conn.execute(
        """INSERT INTO opportunity_event
           (opportunity_id, investigation_id, event_type, previous_status, new_status,
            changed_fields_json, snapshot_json, reason, actor)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (opportunity_id, investigation_id, event_type, previous_status, new_status,
         json.dumps(sorted(set(changed_fields)), ensure_ascii=False),
         json.dumps(snapshot, ensure_ascii=False, sort_keys=True), reason, actor),
    )


def create_opportunity(
    conn, *, investigation_id: int, cluster_id: int, title: str,
    statement: str, fields: dict | None = None, rationale: str = "",
    actor: str = "local_user",
) -> tuple[int, bool]:
    """Cria oportunidade, conclusão e vínculo ao problema primário atomicamente."""
    _investigation(conn, investigation_id)
    _positive_id(cluster_id, "cluster_id")
    cluster = problem_store.get_cluster(conn, investigation_id, cluster_id)
    if cluster is None:
        raise OpportunityError(f"Cluster #{cluster_id} não encontrado nesta investigação.")
    if cluster["review_status"] == "rejected":
        raise OpportunityError("Não é possível criar oportunidade a partir de um cluster rejeitado.")

    title = _required(title or cluster["label"], "title", TEXT_LIMITS["title"])
    statement = _required(statement, "statement", 3000)
    rationale = _optional(rationale, "rationale", 1000)
    actor = _required(actor, "actor", 120)
    normalized_fields = {}
    for field, value in (fields or {}).items():
        if field not in TEXT_LIMITS or field == "title":
            raise OpportunityError(f"Campo de criação não permitido: {field}.")
        normalized_fields[field] = _optional(value, field, TEXT_LIMITS[field])

    try:
        with transaction(conn):
            existing = conn.execute(
                """SELECT o.id, o.title, c.text AS statement
                   FROM opportunity o
                   JOIN opportunity_cluster oc ON oc.opportunity_id=o.id
                   JOIN conclusion c ON c.id=o.conclusion_id
                   WHERE o.investigation_id=? AND oc.cluster_id=?
                     AND oc.relation='primary_problem'""",
                (investigation_id, cluster_id),
            ).fetchone()
            if existing is not None:
                if existing["title"].casefold() == title.casefold() and existing["statement"].casefold() == statement.casefold():
                    return existing["id"], False
                raise OpportunityError(
                    f"O cluster #{cluster_id} já é o problema primário da oportunidade #{existing['id']}. "
                    "Atualize o registro existente ou escolha outro cluster."
                )

            conclusion_cur = conn.execute(
                """INSERT INTO conclusion
                   (investigation_id, text, conclusion_type, status)
                   VALUES (?, ?, 'opportunity', 'draft')""",
                (investigation_id, statement),
            )
            conclusion_id = conclusion_cur.lastrowid
            conn.execute(
                """INSERT INTO conclusion_claim
                   (conclusion_id, claim_id, investigation_id, relation, position)
                   VALUES (?, ?, ?, 'qualifies', 0)""",
                (conclusion_id, cluster["claim_id"], investigation_id),
            )
            columns = ", ".join(normalized_fields)
            values = list(normalized_fields.values())
            if columns:
                sql = (
                    "INSERT INTO opportunity (investigation_id, conclusion_id, title, "
                    + columns + ") VALUES (?, ?, ?, "
                    + ", ".join("?" for _ in values) + ")"
                )
                cur = conn.execute(sql, [investigation_id, conclusion_id, title, *values])
            else:
                cur = conn.execute(
                    "INSERT INTO opportunity (investigation_id, conclusion_id, title) VALUES (?, ?, ?)",
                    (investigation_id, conclusion_id, title),
                )
            opportunity_id = cur.lastrowid
            conn.execute(
                """INSERT INTO opportunity_cluster
                   (opportunity_id, cluster_id, investigation_id, relation, rationale)
                   VALUES (?, ?, ?, 'primary_problem', ?)""",
                (opportunity_id, cluster_id, investigation_id, rationale),
            )
            _event(
                conn, opportunity_id=opportunity_id, investigation_id=investigation_id,
                event_type="created", changed_fields=("title", "statement", *normalized_fields.keys(), "primary_cluster"),
                reason="Registro estruturado criado a partir de cluster de problema.", actor=actor,
            )
            return opportunity_id, True
    except sqlite3.IntegrityError as exc:
        message = str(exc)
        if "ready_for_validation" in message:
            raise OpportunityError("O registro ainda não contém os campos necessários para ficar pronto para validação.") from exc
        raise OpportunityError("Não foi possível criar a oportunidade; verifique os vínculos e a investigação.") from exc


def add_related_cluster(
    conn, *, investigation_id: int, opportunity_id: int, cluster_id: int,
    relation: str, rationale: str = "", actor: str = "local_user",
) -> bool:
    _investigation(conn, investigation_id)
    _positive_id(opportunity_id, "opportunity_id")
    _positive_id(cluster_id, "cluster_id")
    if relation not in CLUSTER_RELATIONS:
        raise OpportunityError(f"relation precisa ser um destes valores: {', '.join(sorted(CLUSTER_RELATIONS))}.")
    rationale = _optional(rationale, "rationale", 1000)
    actor = _required(actor, "actor", 120)
    cluster = problem_store.get_cluster(conn, investigation_id, cluster_id)
    if cluster is None:
        raise OpportunityError(f"Cluster #{cluster_id} não encontrado nesta investigação.")
    if cluster["review_status"] == "rejected":
        raise OpportunityError("Não é possível associar um cluster rejeitado a uma oportunidade.")
    try:
        with transaction(conn):
            if conn.execute(
                "SELECT 1 FROM opportunity WHERE id=? AND investigation_id=?",
                (opportunity_id, investigation_id),
            ).fetchone() is None:
                raise OpportunityError(f"Oportunidade #{opportunity_id} não encontrada nesta investigação.")
            existing = conn.execute(
                "SELECT relation FROM opportunity_cluster WHERE opportunity_id=? AND cluster_id=? AND investigation_id=?",
                (opportunity_id, cluster_id, investigation_id),
            ).fetchone()
            if existing is not None:
                if existing["relation"] == relation:
                    return False
                raise OpportunityError("Esse cluster já está associado à oportunidade com outra relação.")
            conn.execute(
                """INSERT INTO opportunity_cluster
                   (opportunity_id, cluster_id, investigation_id, relation, rationale)
                   VALUES (?, ?, ?, ?, ?)""",
                (opportunity_id, cluster_id, investigation_id, relation, rationale),
            )
            conn.execute(
                """INSERT OR IGNORE INTO conclusion_claim
                   (conclusion_id, claim_id, investigation_id, relation, position)
                   SELECT conclusion_id, ?, investigation_id, 'qualifies', 0
                   FROM opportunity WHERE id=? AND investigation_id=?""",
                (cluster["claim_id"], opportunity_id, investigation_id),
            )
            _event(
                conn, opportunity_id=opportunity_id, investigation_id=investigation_id,
                event_type="cluster_added", changed_fields=("clusters",),
                reason=rationale or f"Cluster #{cluster_id} associado como {relation}.", actor=actor,
            )
            return True
    except sqlite3.IntegrityError as exc:
        raise OpportunityError("Não foi possível associar o cluster; verifique se a relação é válida.") from exc


def update_opportunity(
    conn, *, investigation_id: int, opportunity_id: int, changes: dict,
    reason: str = "", actor: str = "local_user",
) -> bool:
    _investigation(conn, investigation_id)
    _positive_id(opportunity_id, "opportunity_id")
    if not isinstance(changes, dict) or not changes:
        raise OpportunityError("Informe pelo menos um campo para atualizar.")
    unknown = set(changes) - UPDATE_FIELDS
    if unknown:
        raise OpportunityError(f"Campos não reconhecidos: {', '.join(sorted(unknown))}.")
    actor = _required(actor, "actor", 120)
    reason = _optional(reason, "reason", 1000)
    normalized = {}
    for field, value in changes.items():
        if field == "statement":
            normalized[field] = _required(value, field, 3000)
        elif field == "title":
            normalized[field] = _required(value, field, TEXT_LIMITS[field])
        else:
            normalized[field] = _optional(value, field, TEXT_LIMITS[field])

    try:
        with transaction(conn):
            row = conn.execute(
                """SELECT o.*, c.text AS statement
                   FROM opportunity o JOIN conclusion c ON c.id=o.conclusion_id
                   WHERE o.id=? AND o.investigation_id=?""",
                (opportunity_id, investigation_id),
            ).fetchone()
            if row is None:
                raise OpportunityError(f"Oportunidade #{opportunity_id} não encontrada nesta investigação.")
            changed = [field for field, value in normalized.items() if row[field] != value]
            if not changed:
                return False
            opportunity_fields = [field for field in changed if field != "statement"]
            if opportunity_fields:
                assignments = ", ".join(f"{field}=?" for field in opportunity_fields)
                conn.execute(
                    f"UPDATE opportunity SET {assignments}, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                    "WHERE id=? AND investigation_id=?",
                    (*[normalized[field] for field in opportunity_fields], opportunity_id, investigation_id),
                )
            if "statement" in changed:
                conn.execute(
                    """UPDATE conclusion SET text=?, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                       WHERE id=? AND investigation_id=?""",
                    (normalized["statement"], row["conclusion_id"], investigation_id),
                )
            _event(
                conn, opportunity_id=opportunity_id, investigation_id=investigation_id,
                event_type="updated", changed_fields=changed,
                reason=reason, actor=actor,
            )
            return True
    except sqlite3.IntegrityError as exc:
        if "ready_for_validation" in str(exc):
            raise OpportunityError(
                "Não é possível deixar o registro pronto para validação: preencha comprador, alternativas, solução, proposta de valor, premissas e perguntas em aberto."
            ) from exc
        raise OpportunityError("Não foi possível atualizar a oportunidade; confira os dados informados.") from exc


def set_opportunity_status(
    conn, *, investigation_id: int, opportunity_id: int, status: str,
    reason: str = "", actor: str = "local_user",
) -> bool:
    _investigation(conn, investigation_id)
    _positive_id(opportunity_id, "opportunity_id")
    if status not in OPPORTUNITY_STATUSES:
        raise OpportunityError(f"status inválido. Valores aceitos: {', '.join(sorted(OPPORTUNITY_STATUSES))}.")
    reason = _optional(reason, "reason", 1000)
    actor = _required(actor, "actor", 120)
    if status in {"rejected", "archived"} and not reason:
        raise OpportunityError("Informe --reason ao rejeitar ou arquivar uma oportunidade.")
    try:
        with transaction(conn):
            row = conn.execute(
                "SELECT status FROM opportunity WHERE id=? AND investigation_id=?",
                (opportunity_id, investigation_id),
            ).fetchone()
            if row is None:
                raise OpportunityError(f"Oportunidade #{opportunity_id} não encontrada nesta investigação.")
            previous = row["status"]
            if previous == status:
                return False
            if status == "ready_for_validation":
                full = conn.execute(
                    "SELECT * FROM opportunity WHERE id=? AND investigation_id=?",
                    (opportunity_id, investigation_id),
                ).fetchone()
                missing = [field for field in READY_FIELDS if not str(full[field]).strip()]
                if missing:
                    labels = {
                        "buyer_hypothesis": "hipótese de comprador",
                        "current_alternatives_hypothesis": "alternativas atuais",
                        "solution_hypothesis": "hipótese de solução",
                        "value_proposition_hypothesis": "proposta de valor",
                        "key_assumptions": "premissas principais",
                        "open_questions": "perguntas em aberto",
                    }
                    raise OpportunityError(
                        "Antes de marcar como ready_for_validation, preencha: "
                        + ", ".join(labels[field] for field in missing) + "."
                    )
            conn.execute(
                "UPDATE opportunity SET status=?, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                "WHERE id=? AND investigation_id=?",
                (status, opportunity_id, investigation_id),
            )
            _event(
                conn, opportunity_id=opportunity_id, investigation_id=investigation_id,
                event_type="status_changed", previous_status=previous, new_status=status,
                changed_fields=("status",), reason=reason, actor=actor,
            )
            return True
    except sqlite3.IntegrityError as exc:
        if "ready_for_validation" in str(exc):
            raise OpportunityError("O banco recusou o estado ready_for_validation porque faltam campos obrigatórios.") from exc
        raise OpportunityError("Não foi possível alterar o estado da oportunidade.") from exc


def list_opportunities(
    conn, investigation_id: int, *, status: str | None = None, include_closed: bool = False,
) -> list[dict]:
    _investigation(conn, investigation_id)
    if status is not None and status not in OPPORTUNITY_STATUSES:
        raise OpportunityError(f"status inválido. Valores aceitos: {', '.join(sorted(OPPORTUNITY_STATUSES))}.")
    where = ["o.investigation_id=?"]
    params: list[object] = [investigation_id]
    if status:
        where.append("o.status=?")
        params.append(status)
    elif not include_closed:
        where.append("o.status NOT IN ('rejected', 'archived')")
    rows = conn.execute(
        f"""SELECT o.*, c.text AS statement, c.status AS conclusion_status,
                   (SELECT pc.label FROM opportunity_cluster oc
                     JOIN problem_cluster pc ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
                    WHERE oc.opportunity_id=o.id AND oc.investigation_id=o.investigation_id
                      AND oc.relation='primary_problem' LIMIT 1) AS primary_cluster_label,
                   (SELECT COUNT(*) FROM opportunity_cluster oc
                    WHERE oc.opportunity_id=o.id AND oc.investigation_id=o.investigation_id) AS cluster_count
              FROM opportunity o JOIN conclusion c
                ON c.id=o.conclusion_id AND c.investigation_id=o.investigation_id
             WHERE {' AND '.join(where)} ORDER BY o.created_at, o.id""",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def get_opportunity(conn, investigation_id: int, opportunity_id: int) -> dict | None:
    _investigation(conn, investigation_id)
    _positive_id(opportunity_id, "opportunity_id")
    row = conn.execute(
        """SELECT o.*, c.text AS statement, c.status AS conclusion_status
           FROM opportunity o JOIN conclusion c
             ON c.id=o.conclusion_id AND c.investigation_id=o.investigation_id
           WHERE o.id=? AND o.investigation_id=?""",
        (opportunity_id, investigation_id),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["clusters"] = []
    for link in conn.execute(
        """SELECT cluster_id, relation, rationale
           FROM opportunity_cluster WHERE opportunity_id=? AND investigation_id=?
           ORDER BY CASE relation WHEN 'primary_problem' THEN 0 ELSE 1 END, cluster_id""",
        (opportunity_id, investigation_id),
    ).fetchall():
        cluster = problem_store.get_cluster(conn, investigation_id, link["cluster_id"])
        if cluster is None:
            continue
        cluster["opportunity_relation"] = link["relation"]
        cluster["opportunity_rationale"] = link["rationale"]
        result["clusters"].append(cluster)
    events = conn.execute(
        """SELECT event_type, previous_status, new_status, changed_fields_json,
                  snapshot_json, reason, actor, created_at
           FROM opportunity_event WHERE opportunity_id=? AND investigation_id=? ORDER BY id""",
        (opportunity_id, investigation_id),
    ).fetchall()
    result["history"] = []
    for event in events:
        item = dict(event)
        try:
            item["changed_fields"] = json.loads(item.pop("changed_fields_json"))
            item["snapshot"] = json.loads(item.pop("snapshot_json"))
        except (TypeError, json.JSONDecodeError):
            item["changed_fields"] = []
            item["snapshot"] = {}
        result["history"].append(item)
    return result

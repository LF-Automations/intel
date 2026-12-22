"""Experimentos e observações de validação, vinculados a oportunidades e evidências existentes."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import date, datetime, timezone

from intel.db import transaction

EXPERIMENT_STATUSES = frozenset({"draft", "planned", "running", "completed", "cancelled"})
EXPERIMENT_RESULTS = frozenset({"supports", "contradicts", "mixed", "inconclusive"})
OBSERVATION_TYPES = frozenset({
    "public_complaint",
    "interview",
    "survey",
    "demo_request",
    "pilot_participation",
    "active_use",
    "letter_of_intent",
    "payment",
    "internal_test",
})
OBSERVATION_EVIDENCE_RELATIONS = frozenset({"supports", "contradicts", "context"})

EXPERIMENT_FIELDS = {
    "title": 160,
    "hypothesis": 3000,
    "audience": 2000,
    "method": 2000,
    "success_criteria": 2000,
    "failure_criteria": 2000,
}


class ExperimentError(ValueError):
    """Erro de validação, transição ou persistência de experimentos."""


def _required(value, field: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise ExperimentError(f"{field} precisa ser um texto.")
    value = value.strip()
    if not value or len(value) > max_length:
        raise ExperimentError(f"{field} precisa ter entre 1 e {max_length} caracteres.")
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        raise ExperimentError(f"{field} contém caracteres de controle.")
    return value


def _optional(value, field: str, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise ExperimentError(f"{field} precisa ser texto com até {max_length} caracteres.")
    if any(unicodedata.category(ch).startswith("C") and ch not in "\n\t" for ch in value):
        raise ExperimentError(f"{field} contém caracteres de controle.")
    return value.strip()


def _positive_id(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ExperimentError(f"{field} deve ser um inteiro positivo.")
    return value


def _positive_optional_int(value, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ExperimentError(f"{field} deve ser um inteiro positivo ou None.")
    return value


def _investigation(conn, investigation_id: int) -> None:
    _positive_id(investigation_id, "investigation_id")
    if conn.execute("SELECT 1 FROM investigation WHERE id=?", (investigation_id,)).fetchone() is None:
        raise ExperimentError(f"Investigação não encontrada: #{investigation_id}.")


def _normalize_datetime(value: str | None) -> str:
    if value in (None, ""):
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not isinstance(value, str) or len(value) > 40:
        raise ExperimentError("observed_at precisa ser YYYY-MM-DD ou ISO 8601.")
    raw = value.strip()
    try:
        if len(raw) == 10:
            return date.fromisoformat(raw).isoformat() + "T00:00:00Z"
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ExperimentError("observed_at precisa ser uma data válida em ISO 8601.") from None


def _experiment_row(conn, investigation_id: int, experiment_id: int):
    return conn.execute(
        "SELECT * FROM opportunity_experiment WHERE id=? AND investigation_id=?",
        (experiment_id, investigation_id),
    ).fetchone()


def _observation_detail(conn, investigation_id: int, observation_id: int) -> dict:
    row = conn.execute(
        """SELECT * FROM opportunity_experiment_observation
           WHERE id=? AND investigation_id=?""",
        (observation_id, investigation_id),
    ).fetchone()
    if row is None:
        raise ExperimentError(f"Observação #{observation_id} não encontrada nesta investigação.")
    item = dict(row)
    item["evidence"] = [dict(evidence) for evidence in conn.execute(
        """SELECT l.evidence_id, l.relation, l.rationale, l.created_at,
                  e.review_status, e.evidence_type, e.content_kind, e.context_scope,
                  e.document_id, e.excerpt, d.title AS document_title, d.url,
                  s.name AS source_name, v.origin_version_hash, v.reviewed_version_hash,
                  v.current_version_hash, v.source_version_status, v.review_version_status
           FROM opportunity_experiment_observation_evidence l
           JOIN evidence e ON e.id=l.evidence_id AND e.investigation_id=l.investigation_id
           JOIN search_document d ON d.id=e.document_id
           JOIN evidence_source_version_status v ON v.evidence_id=e.id
           LEFT JOIN research_source s ON s.id=d.source_id
           WHERE l.observation_id=? AND l.investigation_id=?
           ORDER BY l.evidence_id""",
        (observation_id, investigation_id),
    ).fetchall()]
    return item


def _list_observations(conn, investigation_id: int, experiment_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT id FROM opportunity_experiment_observation
           WHERE experiment_id=? AND investigation_id=? ORDER BY observed_at, id""",
        (experiment_id, investigation_id),
    ).fetchall()
    return [_observation_detail(conn, investigation_id, row["id"]) for row in rows]


def _snapshot(conn, investigation_id: int, experiment_id: int) -> dict:
    row = _experiment_row(conn, investigation_id, experiment_id)
    if row is None:
        raise ExperimentError(f"Experimento #{experiment_id} não encontrado nesta investigação.")
    return {"experiment": dict(row), "observations": _list_observations(conn, investigation_id, experiment_id)}


def _event(
    conn, *, investigation_id: int, experiment_id: int, event_type: str,
    previous_status: str | None = None, new_status: str | None = None,
    changed_fields=(), reason: str = "", actor: str = "local_user",
) -> None:
    snapshot = _snapshot(conn, investigation_id, experiment_id)
    conn.execute(
        """INSERT INTO opportunity_experiment_event
           (investigation_id, experiment_id, event_type, previous_status, new_status,
            changed_fields_json, snapshot_json, reason, actor)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (investigation_id, experiment_id, event_type, previous_status, new_status,
         json.dumps(sorted(set(changed_fields)), ensure_ascii=False),
         json.dumps(snapshot, ensure_ascii=False, sort_keys=True), reason, actor),
    )


def create_experiment(
    conn, *, investigation_id: int, opportunity_id: int, title: str,
    hypothesis: str, audience: str, method: str, success_criteria: str,
    failure_criteria: str, target_sample: int | None = None,
    actor: str = "local_user",
) -> int:
    """Cria um experimento draft vinculado à oportunidade na mesma investigação."""
    _investigation(conn, investigation_id)
    _positive_id(opportunity_id, "opportunity_id")
    title = _required(title, "title", EXPERIMENT_FIELDS["title"])
    hypothesis = _required(hypothesis, "hypothesis", EXPERIMENT_FIELDS["hypothesis"])
    audience = _required(audience, "audience", EXPERIMENT_FIELDS["audience"])
    method = _required(method, "method", EXPERIMENT_FIELDS["method"])
    success_criteria = _required(success_criteria, "success_criteria", EXPERIMENT_FIELDS["success_criteria"])
    failure_criteria = _required(failure_criteria, "failure_criteria", EXPERIMENT_FIELDS["failure_criteria"])
    target_sample = _positive_optional_int(target_sample, "target_sample")
    actor = _required(actor, "actor", 120)
    try:
        with transaction(conn):
            opportunity = conn.execute(
                "SELECT status FROM opportunity WHERE id=? AND investigation_id=?",
                (opportunity_id, investigation_id),
            ).fetchone()
            if opportunity is None:
                raise ExperimentError(f"Oportunidade #{opportunity_id} não encontrada nesta investigação.")
            if opportunity["status"] in {"rejected", "archived"}:
                raise ExperimentError("Não é possível criar experimento para uma oportunidade rejeitada ou arquivada.")
            cur = conn.execute(
                """INSERT INTO opportunity_experiment
                   (investigation_id, opportunity_id, title, hypothesis, audience, method,
                    success_criteria, failure_criteria, target_sample)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (investigation_id, opportunity_id, title, hypothesis, audience, method,
                 success_criteria, failure_criteria, target_sample),
            )
            experiment_id = cur.lastrowid
            _event(
                conn, investigation_id=investigation_id, experiment_id=experiment_id,
                event_type="created", changed_fields=tuple(EXPERIMENT_FIELDS) + ("target_sample",),
                actor=actor,
            )
            return experiment_id
    except sqlite3.IntegrityError as exc:
        raise ExperimentError("Não foi possível criar o experimento; confira oportunidade e investigação.") from exc


def list_experiments(
    conn, investigation_id: int, opportunity_id: int, *, status: str | None = None,
) -> list[dict]:
    _investigation(conn, investigation_id)
    _positive_id(opportunity_id, "opportunity_id")
    if status is not None and status not in EXPERIMENT_STATUSES:
        raise ExperimentError(f"status inválido. Valores aceitos: {', '.join(sorted(EXPERIMENT_STATUSES))}.")
    if conn.execute(
        "SELECT 1 FROM opportunity WHERE id=? AND investigation_id=?",
        (opportunity_id, investigation_id),
    ).fetchone() is None:
        raise ExperimentError(f"Oportunidade #{opportunity_id} não encontrada nesta investigação.")
    sql = """SELECT x.*,
                (SELECT COUNT(*) FROM opportunity_experiment_observation o
                  WHERE o.experiment_id=x.id AND o.investigation_id=x.investigation_id) AS observation_count
             FROM opportunity_experiment x
             WHERE x.investigation_id=? AND x.opportunity_id=?"""
    params: list[object] = [investigation_id, opportunity_id]
    if status:
        sql += " AND x.status=?"
        params.append(status)
    sql += " ORDER BY x.created_at, x.id"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def get_experiment(conn, investigation_id: int, experiment_id: int) -> dict | None:
    _investigation(conn, investigation_id)
    _positive_id(experiment_id, "experiment_id")
    row = _experiment_row(conn, investigation_id, experiment_id)
    if row is None:
        return None
    item = dict(row)
    item["observations"] = _list_observations(conn, investigation_id, experiment_id)
    item["history"] = []
    for event in conn.execute(
        """SELECT event_type, previous_status, new_status, changed_fields_json,
                  snapshot_json, reason, actor, created_at
           FROM opportunity_experiment_event
           WHERE experiment_id=? AND investigation_id=? ORDER BY id""",
        (experiment_id, investigation_id),
    ).fetchall():
        entry = dict(event)
        try:
            entry["changed_fields"] = json.loads(entry.pop("changed_fields_json"))
            entry["snapshot"] = json.loads(entry.pop("snapshot_json"))
        except (TypeError, json.JSONDecodeError):
            entry["changed_fields"] = []
            entry["snapshot"] = {}
        item["history"].append(entry)
    return item


def update_experiment(
    conn, *, investigation_id: int, experiment_id: int, changes: dict,
    reason: str = "", actor: str = "local_user",
) -> bool:
    _investigation(conn, investigation_id)
    _positive_id(experiment_id, "experiment_id")
    if not isinstance(changes, dict) or not changes:
        raise ExperimentError("Informe pelo menos um campo para atualizar.")
    unknown = set(changes) - (set(EXPERIMENT_FIELDS) | {"target_sample"})
    if unknown:
        raise ExperimentError(f"Campos não reconhecidos: {', '.join(sorted(unknown))}.")
    actor = _required(actor, "actor", 120)
    reason = _optional(reason, "reason", 1000)
    normalized = {}
    for field, value in changes.items():
        if field == "target_sample":
            normalized[field] = _positive_optional_int(value, field)
        else:
            normalized[field] = _required(value, field, EXPERIMENT_FIELDS[field])
    try:
        with transaction(conn):
            row = _experiment_row(conn, investigation_id, experiment_id)
            if row is None:
                raise ExperimentError(f"Experimento #{experiment_id} não encontrado nesta investigação.")
            if row["status"] not in {"draft", "planned"}:
                raise ExperimentError("Os campos do experimento ficam congelados após iniciar ou encerrar a execução.")
            changed = [field for field, value in normalized.items() if row[field] != value]
            if not changed:
                return False
            assignments = ", ".join(f"{field}=?" for field in changed)
            conn.execute(
                f"UPDATE opportunity_experiment SET {assignments}, "
                "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id=? AND investigation_id=?",
                (*[normalized[field] for field in changed], experiment_id, investigation_id),
            )
            _event(
                conn, investigation_id=investigation_id, experiment_id=experiment_id,
                event_type="updated", changed_fields=changed, reason=reason, actor=actor,
            )
            return True
    except sqlite3.IntegrityError as exc:
        raise ExperimentError("Não foi possível atualizar o experimento; confira os campos informados.") from exc


def set_experiment_status(
    conn, *, investigation_id: int, experiment_id: int, status: str,
    reason: str = "", result: str | None = None, result_summary: str = "",
    actor: str = "local_user",
) -> bool:
    _investigation(conn, investigation_id)
    _positive_id(experiment_id, "experiment_id")
    if status not in EXPERIMENT_STATUSES:
        raise ExperimentError(f"status inválido. Valores aceitos: {', '.join(sorted(EXPERIMENT_STATUSES))}.")
    actor = _required(actor, "actor", 120)
    transitions = {
        "draft": {"planned", "cancelled"},
        "planned": {"running", "cancelled"},
        "running": {"completed", "cancelled"},
        "completed": set(),
        "cancelled": set(),
    }
    try:
        with transaction(conn):
            row = _experiment_row(conn, investigation_id, experiment_id)
            if row is None:
                raise ExperimentError(f"Experimento #{experiment_id} não encontrado nesta investigação.")
            previous = row["status"]
            if previous == status:
                return False
            if status not in transitions[previous]:
                raise ExperimentError(f"Transição de estado não permitida: {previous} -> {status}.")
            normalized_reason = _optional(reason, "reason", 1000)
            if status == "cancelled" and not normalized_reason:
                raise ExperimentError("Informe --reason ao cancelar um experimento.")
            if status == "completed":
                if result not in EXPERIMENT_RESULTS:
                    raise ExperimentError(f"Ao concluir, informe --result entre: {', '.join(sorted(EXPERIMENT_RESULTS))}.")
                normalized_result_summary = _required(result_summary, "result_summary", 3000)
            elif result is not None or result_summary:
                raise ExperimentError("--result e --result-summary só podem ser informados ao concluir o experimento.")
            else:
                normalized_result_summary = ""
            conn.execute(
                """UPDATE opportunity_experiment
                   SET status=?, result=?, result_summary=?,
                       updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   WHERE id=? AND investigation_id=?""",
                (status, result if status == "completed" else None,
                 normalized_result_summary, experiment_id, investigation_id),
            )
            _event(
                conn, investigation_id=investigation_id, experiment_id=experiment_id,
                event_type="status_changed", previous_status=previous, new_status=status,
                changed_fields=("status", "result", "result_summary") if status == "completed" else ("status",),
                reason=normalized_reason, actor=actor,
            )
            return True
    except sqlite3.IntegrityError as exc:
        raise ExperimentError(f"O banco recusou a transição do experimento: {exc}.") from exc


def add_observation(
    conn, *, investigation_id: int, experiment_id: int, observation_type: str,
    summary: str, observed_at: str | None = None, quantity: int = 1,
    interpretation: str = "", actor: str = "local_user",
) -> int:
    _investigation(conn, investigation_id)
    _positive_id(experiment_id, "experiment_id")
    if observation_type not in OBSERVATION_TYPES:
        raise ExperimentError(
            f"type inválido. Valores aceitos: {', '.join(sorted(OBSERVATION_TYPES))}."
        )
    summary = _required(summary, "summary", 3000)
    interpretation = _optional(interpretation, "interpretation", 2000)
    observed_at = _normalize_datetime(observed_at)
    quantity = _positive_optional_int(quantity, "quantity")
    if quantity is None:
        raise ExperimentError("quantity precisa ser um inteiro positivo.")
    actor = _required(actor, "actor", 120)
    try:
        with transaction(conn):
            experiment = _experiment_row(conn, investigation_id, experiment_id)
            if experiment is None:
                raise ExperimentError(f"Experimento #{experiment_id} não encontrado nesta investigação.")
            if experiment["status"] != "running":
                raise ExperimentError("Registre observações somente enquanto o experimento estiver running.")
            cur = conn.execute(
                """INSERT INTO opportunity_experiment_observation
                   (investigation_id, experiment_id, observation_type, observed_at,
                    summary, quantity, interpretation)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (investigation_id, experiment_id, observation_type, observed_at,
                 summary, quantity, interpretation),
            )
            observation_id = cur.lastrowid
            _event(
                conn, investigation_id=investigation_id, experiment_id=experiment_id,
                event_type="observation_added", changed_fields=("observations",),
                reason=f"Observação #{observation_id} registrada.", actor=actor,
            )
            return observation_id
    except sqlite3.IntegrityError as exc:
        raise ExperimentError("Não foi possível registrar a observação; confira experimento e investigação.") from exc


def list_observations(conn, investigation_id: int, experiment_id: int) -> list[dict]:
    _investigation(conn, investigation_id)
    _positive_id(experiment_id, "experiment_id")
    if _experiment_row(conn, investigation_id, experiment_id) is None:
        raise ExperimentError(f"Experimento #{experiment_id} não encontrado nesta investigação.")
    return _list_observations(conn, investigation_id, experiment_id)


def add_observation_evidence(
    conn, *, investigation_id: int, experiment_id: int, observation_id: int,
    evidence_id: int, relation: str, rationale: str = "", actor: str = "local_user",
) -> bool:
    _investigation(conn, investigation_id)
    _positive_id(experiment_id, "experiment_id")
    _positive_id(observation_id, "observation_id")
    _positive_id(evidence_id, "evidence_id")
    if relation not in OBSERVATION_EVIDENCE_RELATIONS:
        raise ExperimentError(f"relation inválida. Valores aceitos: {', '.join(sorted(OBSERVATION_EVIDENCE_RELATIONS))}.")
    rationale = _optional(rationale, "rationale", 1000)
    actor = _required(actor, "actor", 120)
    try:
        with transaction(conn):
            experiment = _experiment_row(conn, investigation_id, experiment_id)
            if experiment is None:
                raise ExperimentError(f"Experimento #{experiment_id} não encontrado nesta investigação.")
            if experiment["status"] != "running":
                raise ExperimentError("Vincule evidências enquanto o experimento estiver running.")
            observation = conn.execute(
                """SELECT 1 FROM opportunity_experiment_observation
                   WHERE id=? AND experiment_id=? AND investigation_id=?""",
                (observation_id, experiment_id, investigation_id),
            ).fetchone()
            if observation is None:
                raise ExperimentError("A observação não pertence a este experimento/investigação.")
            evidence = conn.execute(
                "SELECT id FROM evidence WHERE id=? AND investigation_id=?",
                (evidence_id, investigation_id),
            ).fetchone()
            if evidence is None:
                raise ExperimentError("A evidência não existe nesta investigação.")
            existing = conn.execute(
                """SELECT relation, rationale FROM opportunity_experiment_observation_evidence
                   WHERE observation_id=? AND evidence_id=? AND investigation_id=?""",
                (observation_id, evidence_id, investigation_id),
            ).fetchone()
            if existing is not None:
                if existing["relation"] == relation and existing["rationale"] == rationale:
                    return False
                raise ExperimentError("Esta evidência já está vinculada à observação com outra relação/justificativa.")
            conn.execute(
                """INSERT INTO opportunity_experiment_observation_evidence
                   (investigation_id, observation_id, evidence_id, relation, rationale)
                   VALUES (?, ?, ?, ?, ?)""",
                (investigation_id, observation_id, evidence_id, relation, rationale),
            )
            _event(
                conn, investigation_id=investigation_id, experiment_id=experiment_id,
                event_type="observation_evidence_linked", changed_fields=("observation_evidence",),
                reason=rationale or f"Evidência #{evidence_id} vinculada à observação #{observation_id} ({relation}).",
                actor=actor,
            )
            return True
    except sqlite3.IntegrityError as exc:
        raise ExperimentError("Não foi possível vincular a evidência; confira os IDs e a investigação.") from exc

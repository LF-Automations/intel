"""Persistência da cadeia documento → evidência → alegação → conclusão.

A camada não decide se uma alegação é verdadeira. Ela registra relações,
classificações preliminares e estados de revisão fornecidos pelo chamador.
"""

import hashlib
import json
import re
import sqlite3
from datetime import date

from intel.db import transaction
from intel.source_versions import ensure_current_version

EVIDENCE_TYPES = frozenset({
    "problem_report", "product_complaint", "feature_request",
    "negative_experience", "positive_experience", "self_promotion",
    "product_launch", "institutional_information", "opinion_hypothesis",
})
EVIDENCE_CONTENT_KINDS = frozenset({
    "unknown", "technical_implementation_question", "project_requirement",
    "project_or_idea_description", "promotional_content",
})
EVIDENCE_CONTEXT_SCOPES = frozenset({
    "unknown", "software_implementation", "business_workflow", "project_process",
})
EVIDENCE_STATUSES = frozenset({"candidate", "needs_review", "accepted", "rejected"})
CLAIM_KINDS = frozenset({"fact", "inference", "hypothesis"})
CLAIM_STATUSES = frozenset({"draft", "needs_review", "supported", "contradicted", "insufficient"})
CLAIM_RELATIONS = frozenset({"supports", "contradicts", "context"})
CONCLUSION_TYPES = frozenset({"finding", "assessment", "opportunity", "recommendation"})
CONCLUSION_STATUSES = frozenset({"draft", "needs_review", "accepted", "rejected"})
CONCLUSION_RELATIONS = frozenset({"supports", "qualifies", "contradicts"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class KnowledgeError(ValueError):
    """Erro de validação da base de conhecimento."""


def _required(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise KnowledgeError(f"{field} não pode ser vazio.")
    return value.strip()


def _optional(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _date(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise KnowledgeError("associated_date deve usar YYYY-MM-DD.")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise KnowledgeError("associated_date deve ser uma data válida.") from None


def _choice(value, allowed, field):
    if value not in allowed:
        raise KnowledgeError(f"{field} inválido. Valores aceitos: {', '.join(sorted(allowed))}.")
    return value


def _confidence(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise KnowledgeError("classification_confidence deve estar entre 0 e 1.")
    return float(value)


def _quote_hash(excerpt: str) -> str:
    normalized = " ".join(excerpt.split()).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def criar_evidencia(
    conn, *, investigation_id: int, document_id: int, excerpt: str,
    evidence_type: str, theme: str = "", problem: str = "",
    content_kind: str = "unknown", context_scope: str = "unknown", associated_date=None,
    context: str = "", limitations: str = "",
    classification_confidence=None, review_status="candidate",
    analysis_run_id=None, classifier_name="manual", classifier_version="manual",
    classification_method="manual", matched_terms=None, source_version_id: int | None = None,
) -> int:
    """Cria evidência por investigação; uma citação repetida retorna o ID existente.

    Metadados do classificador são opcionais e não alteram a evidência se o
    trecho já existir; revisões humanas nunca são sobrescritas por reanálise.
    """
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise KnowledgeError("excerpt não pode ser vazio.")
    # Preserve o trecho original; a normalização ocorre somente no hash de deduplicação.
    evidence_type = _choice(evidence_type, EVIDENCE_TYPES, "evidence_type")
    content_kind = _choice(content_kind, EVIDENCE_CONTENT_KINDS, "content_kind")
    context_scope = _choice(context_scope, EVIDENCE_CONTEXT_SCOPES, "context_scope")
    review_status = _choice(review_status, EVIDENCE_STATUSES, "review_status")
    if source_version_id is not None and (
        isinstance(source_version_id, bool)
        or not isinstance(source_version_id, int)
        or source_version_id <= 0
    ):
        raise KnowledgeError("source_version_id deve ser um inteiro positivo ou None.")
    if review_status == "accepted":
        raise KnowledgeError(
            "Evidência não pode nascer accepted; crie-a pendente e use a revisão humana "
            "com confirm_current_source=True após conferir a versão atual da fonte."
        )
    associated_date = _date(associated_date)
    confidence = _confidence(classification_confidence)
    quote_hash = _quote_hash(excerpt)
    classifier_name = _required(classifier_name, "classifier_name")
    classifier_version = _required(classifier_version, "classifier_version")
    classification_method = _required(classification_method, "classification_method")
    if matched_terms is None:
        matched_terms = []
    if not isinstance(matched_terms, (list, tuple)) or any(
        not isinstance(term, str) or not term.strip() for term in matched_terms
    ):
        raise KnowledgeError("matched_terms deve ser uma lista de textos não vazios.")
    matched_terms_json = json.dumps(
        sorted(set(term.strip() for term in matched_terms)),
        ensure_ascii=False, separators=(",", ":"),
    )
    try:
        with transaction(conn):
            try:
                origin_version_id = ensure_current_version(conn, document_id)
            except (ValueError, KeyError) as exc:
                raise KnowledgeError(str(exc)) from exc
            if source_version_id is not None and source_version_id != origin_version_id:
                raise KnowledgeError(
                    "A fonte mudou durante a análise; o trecho não será vinculado a uma versão diferente da examinada."
                )
            if analysis_run_id is not None:
                analysis = conn.execute(
                    "SELECT investigation_id FROM analysis_run WHERE id=?", (analysis_run_id,)
                ).fetchone()
                if analysis is None or analysis["investigation_id"] != investigation_id:
                    raise KnowledgeError("A execução de análise não pertence à investigação informada.")
            conn.execute(
                """INSERT OR IGNORE INTO evidence
                (investigation_id, document_id, excerpt, evidence_type, theme, problem,
                 content_kind, context_scope, associated_date, context, limitations, classification_confidence,
                 review_status, quote_hash, analysis_run_id, classifier_name,
                 classifier_version, classification_method, matched_terms_json, origin_version_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (investigation_id, document_id, excerpt, evidence_type, _optional(theme),
                 _optional(problem), content_kind, context_scope, associated_date, _optional(context),
                 _optional(limitations), confidence, review_status, quote_hash,
                 analysis_run_id, classifier_name, classifier_version,
                 classification_method, matched_terms_json, origin_version_id),
            )
            row = conn.execute(
                "SELECT id FROM evidence WHERE investigation_id=? AND document_id=? AND quote_hash=?",
                (investigation_id, document_id, quote_hash),
            ).fetchone()
            if row is None:
                raise KnowledgeError("Não foi possível persistir a evidência.")
            return row["id"]
    except sqlite3.IntegrityError as exc:
        raise KnowledgeError("Investigação ou documento inexistente; evidência não criada.") from exc


def atualizar_classificacao_evidencia(
    conn, evidence_id: int, *, evidence_type: str, content_kind: str = "unknown",
    context_scope: str = "unknown", theme: str = "", limitations: str = "",
    classification_confidence=None, classifier_name: str,
    classifier_version: str, classification_method: str = "deterministic_lexical_rules",
    matched_terms=None,
) -> bool:
    """Atualiza apenas metadados automáticos de evidência ainda não revisada.

    A citação, o estado da revisão e as decisões humanas nunca são alterados.
    Só atualiza registros produzidos pelo mesmo classificador e em estado
    candidate/needs_review; evidência manual ou já decidida é preservada.
    """
    if isinstance(evidence_id, bool) or not isinstance(evidence_id, int) or evidence_id <= 0:
        raise KnowledgeError("ID de evidência inválido.")
    evidence_type = _choice(evidence_type, EVIDENCE_TYPES, "evidence_type")
    content_kind = _choice(content_kind, EVIDENCE_CONTENT_KINDS, "content_kind")
    context_scope = _choice(context_scope, EVIDENCE_CONTEXT_SCOPES, "context_scope")
    confidence = _confidence(classification_confidence)
    classifier_name = _required(classifier_name, "classifier_name")
    classifier_version = _required(classifier_version, "classifier_version")
    classification_method = _required(classification_method, "classification_method")
    if matched_terms is None:
        matched_terms = []
    if not isinstance(matched_terms, (list, tuple)) or any(
        not isinstance(term, str) or not term.strip() for term in matched_terms
    ):
        raise KnowledgeError("matched_terms deve ser uma lista de textos não vazios.")
    matched_terms_json = json.dumps(
        sorted(set(term.strip() for term in matched_terms)),
        ensure_ascii=False, separators=(",", ":"),
    )
    with transaction(conn):
        current = conn.execute(
            "SELECT classifier_name, review_status FROM evidence WHERE id=?", (evidence_id,)
        ).fetchone()
        if current is None:
            raise KnowledgeError(f"Evidência não encontrada: #{evidence_id}.")
        if current["classifier_name"] != classifier_name:
            return False
        # Aceites/rejeitados são decisões humanas: não sobrescrever nem tipo,
        # nem tema, nem força heurística, nem metadados que sustentaram a revisão.
        if current["review_status"] in {"accepted", "rejected"}:
            conn.execute(
                "UPDATE evidence SET classification_current=1, "
                "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id=?",
                (evidence_id,),
            )
            return False
        conn.execute(
            """UPDATE evidence SET evidence_type=?, content_kind=?, context_scope=?,
               theme=?, limitations=?, classification_confidence=?, classifier_version=?,
               classification_method=?, matched_terms_json=?, classification_current=1,
               updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id=?""",
            (evidence_type, content_kind, context_scope, _optional(theme), _optional(limitations),
             confidence, classifier_version, classification_method, matched_terms_json, evidence_id),
        )
        return True


def marcar_classificacao_obsoleta(conn, evidence_id: int, *, classifier_name: str,
                                  current_version: str) -> bool:
    """Marca que a versão atual não reproduziu a classificação anterior.

    Não rejeita a evidência nem modifica decisões humanas; apenas preserva a
    informação de que o classificador atual deixou de gerar aquele candidato.
    """
    classifier_name = _required(classifier_name, "classifier_name")
    current_version = _required(current_version, "current_version")
    with transaction(conn):
        cursor = conn.execute(
            """UPDATE evidence SET classification_current=0,
               updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
               WHERE id=? AND classifier_name=? AND classifier_version<>?
                 AND classification_current<>0""",
            (evidence_id, classifier_name, current_version),
        )
        return cursor.rowcount > 0


def atualizar_revisao_evidencia(
    conn, evidence_id: int, review_status: str, *, reason: str = "",
    reviewer: str = "local_user", confirm_current_source: bool = False,
) -> bool:
    """Atualiza a revisão vinculando a decisão à versão atual da fonte.

    Aceitar exige confirmação explícita do chamador. A versão de origem da
    evidência nunca é substituída; reviewed_version_id registra a versão que
    foi efetivamente conferida nesta decisão humana.
    """
    review_status = _choice(review_status, EVIDENCE_STATUSES, "review_status")
    if isinstance(evidence_id, bool) or not isinstance(evidence_id, int) or evidence_id <= 0:
        raise KnowledgeError("ID de evidência inválido.")
    if not isinstance(confirm_current_source, bool):
        raise KnowledgeError("confirm_current_source precisa ser booleano.")
    if review_status == "accepted" and not confirm_current_source:
        raise KnowledgeError(
            "Para aceitar, confirme que a versão atual da fonte foi conferida "
            "(confirm_current_source=True)."
        )
    reason = _optional(reason)
    reviewer = _required(reviewer, "reviewer")
    if len(reason) > 2000:
        raise KnowledgeError("reason deve ter no máximo 2000 caracteres.")
    if len(reviewer) > 120:
        raise KnowledgeError("reviewer deve ter no máximo 120 caracteres.")

    with transaction(conn):
        current = conn.execute(
            "SELECT id, investigation_id, document_id, review_status, reviewed_version_id "
            "FROM evidence WHERE id=?",
            (evidence_id,),
        ).fetchone()
        if current is None:
            raise KnowledgeError(f"Evidência não encontrada: #{evidence_id}.")
        try:
            current_version_id = ensure_current_version(conn, current["document_id"])
        except (ValueError, KeyError) as exc:
            raise KnowledgeError(str(exc)) from exc
        # ensure_current_version pode detectar uma alteração ainda não registrada
        # e disparar a reabertura automática. Leia o estado depois dos triggers
        # para que o evento humano descreva a transição efetiva (needs_review -> accepted).
        current = conn.execute(
            "SELECT id, investigation_id, review_status, reviewed_version_id "
            "FROM evidence WHERE id=?",
            (evidence_id,),
        ).fetchone()
        previous_status = current["review_status"]
        previous_reviewed_version_id = current["reviewed_version_id"]
        reviewed_version_id = current_version_id if review_status == "accepted" else None
        if previous_status == review_status and previous_reviewed_version_id == reviewed_version_id:
            return False

        conn.execute(
            "UPDATE evidence SET review_status=?, reviewed_version_id=?, "
            "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id=?",
            (review_status, reviewed_version_id, evidence_id),
        )
        conn.execute(
            """INSERT INTO evidence_review_event
               (evidence_id, investigation_id, previous_status, new_status, reason, reviewer,
                source_version_id, previous_reviewed_version_id, reviewed_version_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (evidence_id, current["investigation_id"], previous_status,
             review_status, reason, reviewer, current_version_id,
             previous_reviewed_version_id, reviewed_version_id),
        )
    return True


def listar_historico_revisao_evidencia(conn, evidence_id: int):
    if isinstance(evidence_id, bool) or not isinstance(evidence_id, int) or evidence_id <= 0:
        raise KnowledgeError("ID de evidência inválido.")
    exists = conn.execute("SELECT 1 FROM evidence WHERE id=?", (evidence_id,)).fetchone()
    if exists is None:
        raise KnowledgeError(f"Evidência não encontrada: #{evidence_id}.")
    return conn.execute(
        """SELECT ev.id, ev.evidence_id, ev.previous_status, ev.new_status,
                  ev.reason, ev.reviewer, ev.created_at,
                  ev.source_version_id, sv.version_hash AS source_version_hash,
                  ev.previous_reviewed_version_id,
                  pv.version_hash AS previous_reviewed_version_hash,
                  ev.reviewed_version_id, rv.version_hash AS reviewed_version_hash
             FROM evidence_review_event ev
             LEFT JOIN search_document_version sv ON sv.id=ev.source_version_id
             LEFT JOIN search_document_version pv ON pv.id=ev.previous_reviewed_version_id
             LEFT JOIN search_document_version rv ON rv.id=ev.reviewed_version_id
            WHERE ev.evidence_id=? ORDER BY ev.id""",
        (evidence_id,),
    ).fetchall()


def obter_evidencia_por_trecho(conn, *, investigation_id: int, document_id: int, excerpt: str):
    """Recupera uma evidência pelo hash normalizado do trecho, sem alterar sua revisão."""
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise KnowledgeError("excerpt não pode ser vazio.")
    return conn.execute(
        "SELECT * FROM evidence WHERE investigation_id=? AND document_id=? AND quote_hash=?",
        (investigation_id, document_id, _quote_hash(excerpt)),
    ).fetchone()


def obter_evidencia(conn, evidence_id: int):
    return conn.execute(
        """SELECT e.*, d.provider, d.external_id, d.url, d.title, d.published_at,
                  s.name AS source_name, s.base_url AS source_base_url,
                  v.origin_version_hash, v.origin_content_hash, v.reviewed_version_hash,
                  v.reviewed_content_hash, v.current_version_hash, v.current_content_hash,
                  v.source_version_status, v.review_version_status
           FROM evidence e JOIN search_document d ON d.id=e.document_id
           JOIN evidence_source_version_status v ON v.evidence_id=e.id
           LEFT JOIN research_source s ON s.id=d.source_id WHERE e.id=?""",
        (evidence_id,),
    ).fetchone()


def listar_evidencias(conn, investigation_id: int):
    return conn.execute(
        """SELECT e.*, d.provider, d.external_id, d.url, d.title, d.published_at,
                  s.name AS source_name, v.origin_version_hash, v.origin_content_hash,
                  v.reviewed_version_hash, v.reviewed_content_hash,
                  v.current_version_hash, v.current_content_hash,
                  v.source_version_status, v.review_version_status
           FROM evidence e JOIN search_document d ON d.id=e.document_id
           JOIN evidence_source_version_status v ON v.evidence_id=e.id
           LEFT JOIN research_source s ON s.id=d.source_id
           WHERE e.investigation_id=? ORDER BY e.id""",
        (investigation_id,),
    ).fetchall()


def criar_alegacao(conn, *, investigation_id: int, text: str,
                   claim_kind="hypothesis", status="draft") -> int:
    text = _required(text, "text")
    claim_kind = _choice(claim_kind, CLAIM_KINDS, "claim_kind")
    status = _choice(status, CLAIM_STATUSES, "status")
    try:
        with transaction(conn):
            cur = conn.execute(
                "INSERT INTO claim(investigation_id, text, claim_kind, status) VALUES (?, ?, ?, ?)",
                (investigation_id, text, claim_kind, status),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError as exc:
        raise KnowledgeError("Investigação inexistente; alegação não criada.") from exc


def relacionar_alegacao_evidencia(conn, *, claim_id: int, evidence_id: int,
                                  relation: str, rationale: str = "") -> bool:
    relation = _choice(relation, CLAIM_RELATIONS, "relation")
    try:
        with transaction(conn):
            row = conn.execute(
                """SELECT c.id AS claim_id, c.investigation_id, e.id AS evidence_id,
                          e.review_status, e.reviewed_version_id, d.current_version_id
                   FROM claim c JOIN evidence e
                     ON e.id=? AND e.investigation_id=c.investigation_id
                   JOIN search_document d ON d.id=e.document_id
                   WHERE c.id=?""",
                (evidence_id, claim_id),
            ).fetchone()
            if row is None:
                raise KnowledgeError("Alegação e evidência devem existir na mesma investigação.")
            exists = conn.execute(
                "SELECT 1 FROM claim_evidence WHERE claim_id=? AND evidence_id=? AND relation=?",
                (claim_id, evidence_id, relation),
            ).fetchone()
            if exists:
                return False
            if row["review_status"] == "rejected":
                raise KnowledgeError("Evidência rejeitada não pode ser vinculada a uma alegação.")
            if relation in {"supports", "contradicts"} and (
                row["review_status"] != "accepted"
                or row["reviewed_version_id"] is None
                or row["reviewed_version_id"] != row["current_version_id"]
            ):
                raise KnowledgeError(
                    "Evidência precisa estar accepted após conferência da versão atual "
                    "para sustentar ou contradizer uma alegação."
                )
            cur = conn.execute(
                """INSERT INTO claim_evidence
                   (claim_id, evidence_id, investigation_id, relation, rationale)
                   VALUES (?, ?, ?, ?, ?)""",
                (claim_id, evidence_id, row["investigation_id"], relation, _optional(rationale)),
            )
            return cur.rowcount == 1
    except sqlite3.IntegrityError as exc:
        raise KnowledgeError("Relação inválida entre alegação e evidência.") from exc


def listar_evidencias_da_alegacao(conn, claim_id: int):
    return conn.execute(
        """SELECT ce.*, e.excerpt, e.evidence_type, e.content_kind,
                  e.review_status AS evidence_review_status, e.document_id,
                  CASE WHEN e.review_status='accepted'
                            AND e.reviewed_version_id=d.current_version_id
                            AND ce.relation IN ('supports', 'contradicts')
                       THEN 1 ELSE 0 END AS eligible_for_claim_assessment,
                  d.url, d.title, d.published_at,
                  v.origin_version_hash, v.reviewed_version_hash, v.current_version_hash,
                  v.source_version_status, v.review_version_status
           FROM claim_evidence ce JOIN evidence e ON e.id=ce.evidence_id
           JOIN search_document d ON d.id=e.document_id
           JOIN evidence_source_version_status v ON v.evidence_id=e.id
           WHERE ce.claim_id=? ORDER BY e.id""",
        (claim_id,),
    ).fetchall()


def criar_conclusao(conn, *, investigation_id: int, text: str,
                    conclusion_type="finding", status="draft", confidence=None) -> int:
    text = _required(text, "text")
    conclusion_type = _choice(conclusion_type, CONCLUSION_TYPES, "conclusion_type")
    status = _choice(status, CONCLUSION_STATUSES, "status")
    confidence = _confidence(confidence)
    try:
        with transaction(conn):
            cur = conn.execute(
                """INSERT INTO conclusion
                   (investigation_id, text, conclusion_type, status, confidence)
                   VALUES (?, ?, ?, ?, ?)""",
                (investigation_id, text, conclusion_type, status, confidence),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError as exc:
        raise KnowledgeError("Investigação inexistente; conclusão não criada.") from exc


def relacionar_conclusao_alegacao(conn, *, conclusion_id: int, claim_id: int,
                                  relation="supports", position=0) -> bool:
    relation = _choice(relation, CONCLUSION_RELATIONS, "relation")
    if isinstance(position, bool) or not isinstance(position, int) or position < 0:
        raise KnowledgeError("position deve ser um inteiro maior ou igual a zero.")
    try:
        with transaction(conn):
            cur = conn.execute(
                """INSERT OR IGNORE INTO conclusion_claim
                   (conclusion_id, claim_id, investigation_id, relation, position)
                   SELECT c.id, a.id, c.investigation_id, ?, ?
                   FROM conclusion c JOIN claim a
                     ON a.id=? AND a.investigation_id=c.investigation_id
                   WHERE c.id=?""",
                (relation, position, claim_id, conclusion_id),
            )
            if cur.rowcount == 0:
                existe = conn.execute(
                    "SELECT 1 FROM conclusion_claim WHERE conclusion_id=? AND claim_id=?",
                    (conclusion_id, claim_id),
                ).fetchone()
                if existe:
                    return False
                raise KnowledgeError("Conclusão e alegação devem pertencer à mesma investigação.")
            return True
    except sqlite3.IntegrityError as exc:
        raise KnowledgeError("Relação inválida entre conclusão e alegação.") from exc


def obter_cadeia_conclusao(conn, conclusion_id: int):
    """Retorna conclusão → alegações → evidências → documentos/fontes."""
    conclusao = conn.execute("SELECT * FROM conclusion WHERE id=?", (conclusion_id,)).fetchone()
    if conclusao is None:
        return None, []
    alegacoes = conn.execute(
        """SELECT cc.relation AS conclusion_relation, cc.position,
                  c.id AS claim_id, c.text AS claim_text, c.claim_kind, c.status AS claim_status
           FROM conclusion_claim cc JOIN claim c ON c.id=cc.claim_id
           WHERE cc.conclusion_id=? ORDER BY cc.position, c.id""",
        (conclusion_id,),
    ).fetchall()
    cadeia = []
    for claim in alegacoes:
        evidencias = listar_evidencias_da_alegacao(conn, claim["claim_id"])
        cadeia.append({"claim": claim, "evidence": evidencias})
    return conclusao, cadeia

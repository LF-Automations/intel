"""Comandos de análise determinística e consulta às evidências candidatas."""

import contextlib
import json
import sys

from intel import analyzer, knowledge_store
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _safe(value, limit=220):
    text = " ".join(sanitize_terminal(str(value or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cmd_analyze(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            result = analyzer.analyze_investigation(
                conn, args.investigation_id, limit_documents=args.limit_documents
            )
        except analyzer.AnalyzerError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Análise #{result['analysis_run_id']} — { _safe(result['investigation_name']) }")
    print(f"Estado: {result['status']} | classificador: {analyzer.CLASSIFIER_NAME} {analyzer.CLASSIFIER_VERSION}")
    print(
        f"Documentos encontrados: {result['documents_found']} | elegíveis: {result['documents_eligible']} "
        f"| examinados: {result['documents_examined']}"
    )
    print(
        f"Excluídos pelo período: {result['documents_excluded_temporal']} "
        f"| fora do limite: {result['documents_truncated']} "
        f"| sem candidato: {result['documents_without_candidate']}"
    )
    print(f"Evidências candidatas criadas: {result['evidence_created']} | já existentes: {result['evidence_existing']}")
    if result["evidence_by_type"]:
        print("Por tipo: " + " | ".join(
            f"{kind}: {count}" for kind, count in sorted(result["evidence_by_type"].items())
        ))
    if result["documents_found"] == 0:
        print(
            "Nenhum documento está associado a esta investigação. Isso não prova ausência de problemas; "
            "significa apenas que ainda não há material coletado para analisar."
        )
    elif result["evidence_created"] == 0 and result["evidence_existing"] == 0:
        print(
            "Nenhum trecho correspondeu às regras lexicais atuais. Isso não prova ausência de problemas; "
            "revise a cobertura e as consultas antes de tirar conclusões."
        )
    print("Todas as evidências foram salvas como needs_review; a classificação é heurística, não prova.")
    print(f"Consulte: python -m intel evidence list --investigation {result['investigation_id']}")
    return 0


def cmd_evidence_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = analyzer.list_investigation_evidence(
                conn, args.investigation, evidence_type=args.type,
                review_status=args.status, limit=args.limit,
            )
        except analyzer.AnalyzerError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhuma evidência encontrada na investigação #{args.investigation}.")
        return 0
    print(f"Evidências da investigação #{args.investigation}:")
    for row in rows:
        confidence = "n/d" if row["classification_confidence"] is None else f"{row['classification_confidence']:.2f} (força heurística)"
        origin_hash = row["origin_version_hash"]
        origin_label = origin_hash[:16] if origin_hash else "desconhecida"
        review_status = row["review_version_status"]
        print(
            f"#{row['id']} [{row['review_status']}] {row['evidence_type']} "
            f"| conteúdo: {row['content_kind']} | escopo: {row['context_scope']} "
            f"| fonte: {row['source_version_status']} ({origin_label}) "
            f"| revisão da fonte: {review_status} "
            f"| regra: {'vigente' if row['classification_current'] else 'histórica/não reproduzida'} "
            f"| classificador: {row['classifier_version']} "
            f"| {row['published_at'] or 'data desconhecida'} | força: {confidence}"
        )
        print(f"    {_safe(row['title'] or row['excerpt'], 180)}")
        print(f"    Fonte: {_safe(row['source_name'] or row['provider'], 100)} | {_safe(row['url'], 240)}")
        print(f"    Trecho: {_safe(row['excerpt'], 300)}")
    return 0


def cmd_evidence_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        row = analyzer.get_evidence(conn, args.evidence_id)
    if row is None:
        print(f"Evidência não encontrada: #{args.evidence_id}.", file=sys.stderr)
        return 1
    print(f"Evidência #{row['id']} — investigação #{row['investigation_id']}")
    print(
        f"Tipo: {row['evidence_type']} | natureza do conteúdo: {row['content_kind']} "
        f"| revisão: {row['review_status']}"
    )
    print(f"Documento: {row['document_id']} | {row['provider']} / {row['external_id']}")
    print(
        f"Versão de origem: #{row['origin_version_id'] or 'desconhecida'} "
        f"| {row['source_version_status']} "
        f"| hash: {(row['origin_version_hash'] or 'indisponível')[:16]}"
    )
    print(
        f"Versão atual da fonte: #{row['current_source_version_id']} "
        f"| hash: {(row['current_version_hash'] or 'indisponível')[:16]}"
    )
    print(
        f"Versão revisada: #{row['reviewed_version_id'] or 'nenhuma'} "
        f"| estado: {row['review_version_status']} "
        f"| hash: {(row['reviewed_version_hash'] or 'indisponível')[:16]}"
    )
    print(f"Título: {_safe(row['title'], 300)}")
    print(f"Data de publicação: {row['published_at'] or 'desconhecida'}")
    print(f"Fonte: {_safe(row['source_name'] or row['provider'], 160)}")
    print(f"URL: {_safe(row['url'], 500)}")
    print("Trecho original:")
    print(_safe(row["excerpt"], 1200))
    print(f"Tema: {_safe(row['theme'] or '(não classificado)', 160)}")
    print(f"Escopo de contexto: {_safe(row['context_scope'], 80)}")
    print(f"Contexto: {_safe(row['context'], 500)}")
    print(f"Limitações: {_safe(row['limitations'], 800)}")
    rule_status = "vigente na versão atual" if row["classification_current"] else "histórica; não reproduzida pela versão atual"
    print(
        f"Classificador: {row['classifier_name']} {row['classifier_version']} "
        f"({row['classification_method']}) | regra: {rule_status}"
    )
    try:
        terms = json.loads(row["matched_terms_json"] or "[]")
    except (TypeError, ValueError):
        terms = []
    print("Termos que acionaram as regras: " + (", ".join(_safe(term, 80) for term in terms) or "nenhum"))
    score = row["classification_confidence"]
    print("Força heurística: " + (f"{score:.2f}" if score is not None else "não informada"))
    if row["analysis_run_id"] is not None:
        print(f"Execução de análise: #{row['analysis_run_id']}")
    return 0


def cmd_evidence_review(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = knowledge_store.atualizar_revisao_evidencia(
                conn, args.evidence_id, args.status,
                reason=args.reason, reviewer=args.reviewer,
                confirm_current_source=args.confirm_current_source,
            )
        except knowledge_store.KnowledgeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if changed:
        print(f"Evidência #{args.evidence_id}: revisão atualizada para {args.status}.")
        if args.reason:
            print(f"Motivo registrado: {_safe(args.reason, 300)}")
    else:
        print(f"Evidência #{args.evidence_id}: já estava em {args.status}; nenhuma alteração registrada.")
    return 0


def cmd_evidence_history(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = knowledge_store.listar_historico_revisao_evidencia(conn, args.evidence_id)
            evidence = knowledge_store.obter_evidencia(conn, args.evidence_id)
        except knowledge_store.KnowledgeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Histórico de revisão da evidência #{args.evidence_id} — estado atual: {evidence['review_status']}")
    if not rows:
        print("Nenhuma transição registrada desde a instalação do histórico de revisão.")
        return 0
    for row in rows:
        previous = row["previous_status"]
        new = row["new_status"]
        print(
            f"#{row['id']} {previous} -> {new} | {row['created_at']} "
            f"| revisor: {_safe(row['reviewer'], 120)}"
        )
        if row["source_version_id"] is not None:
            print(
                f"    Versão da fonte conferida: #{row['source_version_id']} "
                f"({(row['source_version_hash'] or 'hash indisponível')[:16]})"
            )
        if row["previous_reviewed_version_id"] is not None:
            print(
                f"    Versão revisada anteriormente: #{row['previous_reviewed_version_id']} "
                f"({(row['previous_reviewed_version_hash'] or 'hash indisponível')[:16]})"
            )
        if row["reviewed_version_id"] is not None:
            print(
                f"    Versão aceita/revisada: #{row['reviewed_version_id']} "
                f"({(row['reviewed_version_hash'] or 'hash indisponível')[:16]})"
            )
        if row["reason"]:
            print(f"    Motivo: {_safe(row['reason'], 500)}")
    return 0


def cmd_analysis_history(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = analyzer.list_analysis_runs(conn, args.investigation_id, args.limit)
        except analyzer.AnalyzerError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhuma análise registrada para a investigação #{args.investigation_id}.")
        return 0
    for row in rows:
        print(
            f"#{row['id']} {row['status']} | {row['started_at']} | "
            f"docs: {row['documents_examined']}/{row['documents_found']} | "
            f"evidências novas: {row['evidence_created']} | existentes: {row['evidence_existing']}"
        )
    return 0


def register(sub) -> None:
    analyze = sub.add_parser("analyze", help="classifica documentos coletados e extrai evidências candidatas")
    analyze.add_argument("investigation_id", type=int)
    analyze.add_argument("--limit-documents", type=int, default=500,
                         help="máximo de documentos examinados (1 a 10000; padrão 500)")
    analyze.set_defaults(func=cmd_analyze)

    evidence = sub.add_parser("evidence", help="consultar evidências candidatas")
    actions = evidence.add_subparsers(dest="acao", metavar="ação", required=True)
    listing = actions.add_parser("list", help="lista evidências de uma investigação")
    listing.add_argument("--investigation", type=int, required=True)
    listing.add_argument("--type", choices=sorted(knowledge_store.EVIDENCE_TYPES))
    listing.add_argument("--status", choices=sorted(knowledge_store.EVIDENCE_STATUSES))
    listing.add_argument("--limit", type=int, default=50)
    listing.set_defaults(func=cmd_evidence_list)
    show = actions.add_parser("show", help="mostra uma evidência e sua origem")
    show.add_argument("evidence_id", type=int)
    show.set_defaults(func=cmd_evidence_show)
    review = actions.add_parser("review", help="revisar evidência após conferir a fonte original")
    review.add_argument("evidence_id", type=int)
    review.add_argument("--status", choices=("candidate", "needs_review", "accepted", "rejected"), required=True)
    review.add_argument("--reason", default="", help="motivo da decisão (registrado no histórico)")
    review.add_argument("--reviewer", default="local_user", help="identificador local do revisor")
    review.add_argument(
        "--confirm-current-source", action="store_true",
        help="confirma que a versão atual da fonte foi conferida antes de aceitar",
    )
    review.set_defaults(func=cmd_evidence_review)
    review_history = actions.add_parser("history", help="mostra o histórico de revisão de uma evidência")
    review_history.add_argument("evidence_id", type=int)
    review_history.set_defaults(func=cmd_evidence_history)

    history = sub.add_parser("analysis", help="histórico das análises determinísticas")
    history_actions = history.add_subparsers(dest="acao", metavar="ação", required=True)
    runs = history_actions.add_parser("runs", help="lista análises de uma investigação")
    runs.add_argument("investigation_id", type=int)
    runs.add_argument("--limit", type=int, default=20)
    runs.set_defaults(func=cmd_analysis_history)

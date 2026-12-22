"""CLI para triagem de problemas e agrupamento rastreável por investigação."""

import contextlib
import sys

from intel.problems import store
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _safe(value, limit=240):
    text = " ".join(sanitize_terminal(str(value or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cmd_candidates(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = store.list_problem_candidates(
                conn, args.investigation_id, status=args.status, scope=args.scope,
                limit=args.limit, include_historical=args.include_historical,
            )
        except store.ProblemError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print("Nenhuma evidência encontrada com esses filtros.")
        print("Isso não prova ausência de problemas; verifique fontes, consultas e estados de revisão.")
        return 0
    print(f"Evidências para triagem — investigação #{args.investigation_id}")
    print(f"Filtro: status={args.status} | escopo={args.scope or 'todos'} | limite={args.limit}")
    for row in rows:
        confidence = row["classification_confidence"]
        confidence_text = f" | força {confidence:.2f}" if confidence is not None else ""
        history = " | histórica" if not row["classification_current"] else ""
        duplicate_note = (
            f" | mesmo hash em {row['same_hash_documents']} documentos"
            if row["same_hash_documents"] > 1 else ""
        )
        country = row["country_context"] or "país desconhecido"
        print(
            f"\nEvidência #{row['evidence_id']} [{row['review_status']}] "
            f"{row['evidence_type']} | {row['content_kind']} | {row['context_scope']}"
            f"{confidence_text}{history}{duplicate_note}"
        )
        print(
            f"  Documento #{row['document_id']} | {_safe(row['source_name'] or 'fonte desconhecida', 100)} "
            f"| autor: {_safe(row['author'] or 'desconhecido', 80)} | {country}"
        )
        print(f"  Data: {row['published_at'] or 'desconhecida'} | {_safe(row['title'] or '(sem título)', 180)}")
        print(f"  URL: {_safe(row['url'], 220)}")
        print(f"  Trecho: {_safe(row['excerpt'], 420)}")
    print("\nA lista contém pistas. Somente evidências accepted podem sustentar/contradizer um cluster.")
    print("Autor, domínio e documento distintos não comprovam independência nem pertencimento ao público-alvo.")
    return 0


def cmd_cluster_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            cluster_id, created = store.create_cluster(
                conn, investigation_id=args.investigation_id, label=args.label,
                statement=args.statement, theme=args.theme, context_scope=args.scope,
                target_segment_hypothesis=args.segment, notes=args.notes,
            )
        except store.ProblemError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    action = "criado" if created else "já existia"
    print(f"Cluster #{cluster_id} {action} na investigação #{args.investigation_id}.")
    print("Estado: candidate | claim associada criada como hipótese/draft.")
    print("Associe evidências aceitas como supports e evidências contrárias como contradicts.")
    print(f"Consulte: python -m intel problems cluster show {args.investigation_id} {cluster_id}")
    return 0


def cmd_cluster_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = store.list_clusters(
                conn, args.investigation_id, include_rejected=args.include_rejected
            )
        except store.ProblemError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhum cluster cadastrado na investigação #{args.investigation_id}.")
        return 0
    print(f"Clusters de problemas — investigação #{args.investigation_id}")
    for row in rows:
        print(
            f"#{row['id']} [{row['review_status']}] {row['label']} "
            f"| supports={row['support_documents']} docs/{row['support_fingerprints']} hashes "
            f"| contradiz={row['contradiction_documents']} docs "
            f"| claim #{row['claim_id']} ({row['claim_status']})"
        )
    print("Contagens são documentos/hash observados, não amostras independentes nem prevalência.")
    return 0


def cmd_cluster_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            item = store.get_cluster(conn, args.investigation_id, args.cluster_id)
        except store.ProblemError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if item is None:
        print("Cluster não encontrado nesta investigação.", file=sys.stderr)
        return 1
    summary = item["summary"]
    print(f"Cluster #{item['id']} — {item['label']}")
    print(f"Investigação: #{item['investigation_id']} | revisão: {item['review_status']}")
    print(f"Claim: #{item['claim_id']} [{item['claim_status']}/{item['claim_kind']}] {item['claim_text']}")
    print(f"Tema: {item['theme'] or 'não classificado'} | escopo: {item['context_scope']}")
    print(f"Segmento hipotético: {item['target_segment_hypothesis'] or 'não informado'}")
    print(f"Agrupamento: {item['grouping_method']} | notas: {_safe(item['notes'] or 'nenhuma', 500)}")
    print("\nResumo das evidências")
    print(f"  Documentos de suporte accepted: {summary['support_document_count']}")
    print(f"  Hashes de conteúdo distintos nos suportes: {summary['support_content_fingerprint_count']}")
    print(f"  Documentos adicionais com hash repetido: {summary['possible_duplicate_documents']}")
    print(f"  Documentos de contradição accepted: {summary['contradiction_document_count']}")
    print(f"  Domínios de suporte distintos: {summary['support_source_domain_count']}")
    print(f"  Autores conhecidos nos suportes: {summary['support_known_author_count']}")
    print(f"  Países explicitamente conhecidos: {', '.join(summary['support_known_countries']) or 'nenhum'}")
    print(f"  Documentos de suporte sem país conhecido: {summary['support_country_unknown_document_count']}")
    print(f"  Documentos de contexto ainda não aceitos: {summary['pending_context_document_count']}")
    if item["evidence"]:
        print("\nRelações de evidência")
        for ev in item["evidence"]:
            print(
                f"  Evidência #{ev['evidence_id']} [{ev['evidence_status']}] {ev['relation']} "
                f"| doc #{ev['document_id']} | {_safe(ev['source_name'] or 'fonte desconhecida', 90)}"
            )
            print(f"    {_safe(ev['title'] or '(sem título)', 180)} | {ev['published_at'] or 'data desconhecida'}")
            print(f"    {_safe(ev['url'], 200)}")
            print(f"    {_safe(ev['excerpt'], 300)}")
    else:
        print("\nNenhuma evidência associada.")
    if item["history"]:
        print("\nHistórico de revisão")
        for event in item["history"]:
            print(
                f"  {event['previous_status']} -> {event['new_status']} "
                f"| {event['created_at']} | {event['reviewer']} | {_safe(event['reason'], 220)}"
            )
    for limitation in summary["limitations"]:
        print(f"- Limitação: {limitation}")
    return 0


def cmd_cluster_evidence_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            created = store.add_cluster_evidence(
                conn, investigation_id=args.investigation_id, cluster_id=args.cluster_id,
                evidence_id=args.evidence_id, relation=args.relation, rationale=args.rationale,
            )
        except store.ProblemError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Evidência #{args.evidence_id} {'associada' if created else 'já estava associada'} "
        f"ao cluster #{args.cluster_id} como {args.relation}."
    )
    if args.relation in {"supports", "contradicts"}:
        print("A relação só é aceita com evidência em estado accepted.")
    return 0


def cmd_cluster_review(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = store.review_cluster(
                conn, investigation_id=args.investigation_id, cluster_id=args.cluster_id,
                status=args.status, reason=args.reason, reviewer=args.reviewer,
            )
        except store.ProblemError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not changed:
        print(f"Cluster #{args.cluster_id} já estava em {args.status}; nenhum evento criado.")
    else:
        print(f"Cluster #{args.cluster_id}: revisão atualizada para {args.status}.")
    return 0


def register(sub) -> None:
    root = sub.add_parser("problems", aliases=["problem"], help="triagem e agrupamento rastreável de problemas")
    actions = root.add_subparsers(dest="acao", metavar="ação", required=True)

    candidates = actions.add_parser("candidates", help="lista evidências para triagem, sem aceitá-las")
    candidates.add_argument("investigation_id", type=int)
    candidates.add_argument("--status", choices=("candidate", "needs_review", "accepted", "all"), default="needs_review")
    candidates.add_argument("--scope", choices=sorted(store.CONTEXT_SCOPES))
    candidates.add_argument("--limit", type=int, default=50)
    candidates.add_argument("--include-historical", action="store_true")
    candidates.set_defaults(func=cmd_candidates)

    cluster = actions.add_parser("cluster", help="gerencia clusters de problemas")
    cluster_actions = cluster.add_subparsers(dest="cluster_action", metavar="ação", required=True)

    add = cluster_actions.add_parser("add", help="cria um cluster e sua claim canônica")
    add.add_argument("investigation_id", type=int)
    add.add_argument("label")
    add.add_argument("--statement", required=True, help="afirmação/hipótese canônica do problema")
    add.add_argument("--theme", default="")
    add.add_argument("--scope", choices=sorted(store.CONTEXT_SCOPES), default="unknown")
    add.add_argument("--segment", default="", help="hipótese de segmento/público-alvo")
    add.add_argument("--notes", default="")
    add.set_defaults(func=cmd_cluster_add)

    listing = cluster_actions.add_parser("list", help="lista clusters da investigação")
    listing.add_argument("investigation_id", type=int)
    listing.add_argument("--include-rejected", action="store_true")
    listing.set_defaults(func=cmd_cluster_list)

    show = cluster_actions.add_parser("show", help="mostra cluster, evidências, cobertura e histórico")
    show.add_argument("investigation_id", type=int)
    show.add_argument("cluster_id", type=int)
    show.set_defaults(func=cmd_cluster_show)

    evidence = cluster_actions.add_parser("evidence", help="associa evidências à claim do cluster")
    evidence_actions = evidence.add_subparsers(dest="evidence_action", required=True)
    evidence_add = evidence_actions.add_parser("add")
    evidence_add.add_argument("investigation_id", type=int)
    evidence_add.add_argument("cluster_id", type=int)
    evidence_add.add_argument("evidence_id", type=int)
    evidence_add.add_argument("--relation", choices=sorted(store.EVIDENCE_RELATIONS), required=True)
    evidence_add.add_argument("--rationale", default="")
    evidence_add.set_defaults(func=cmd_cluster_evidence_add)

    review = cluster_actions.add_parser("review", help="revisa o agrupamento, não a verdade da claim")
    review.add_argument("investigation_id", type=int)
    review.add_argument("cluster_id", type=int)
    review.add_argument("--status", choices=sorted(store.CLUSTER_STATUSES), required=True)
    review.add_argument("--reason", default="")
    review.add_argument("--reviewer", default="local_user")
    review.set_defaults(func=cmd_cluster_review)

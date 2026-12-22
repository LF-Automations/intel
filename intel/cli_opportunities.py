"""CLI para estruturar hipóteses de oportunidade sem declarar validação de mercado."""

import contextlib
import sys

from intel.opportunities import store
from intel import cli_experiments
from intel.opportunities import competitive as competitive_store
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


FIELD_ARGS = {
    "buyer_hypothesis": "buyer_hypothesis",
    "user_hypothesis": "user_hypothesis",
    "workflow_context_hypothesis": "workflow_context_hypothesis",
    "current_alternatives_hypothesis": "current_alternatives_hypothesis",
    "solution_hypothesis": "solution_hypothesis",
    "value_proposition_hypothesis": "value_proposition_hypothesis",
    "monetization_hypothesis": "monetization_hypothesis",
    "geography_hypothesis": "geography_hypothesis",
    "key_assumptions": "key_assumptions",
    "open_questions": "open_questions",
    "constraints": "constraints",
    "notes": "notes",
}


def _safe(value, limit=320):
    text = " ".join(sanitize_terminal(str(value or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _fields_from_args(args, *, updating=False):
    output = {}
    for field, attribute in FIELD_ARGS.items():
        value = getattr(args, attribute, None)
        if not updating or value is not None:
            output[field] = value or ""
    return output


def cmd_create(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            opportunity_id, created = store.create_opportunity(
                conn, investigation_id=args.investigation_id, cluster_id=args.cluster_id,
                title=args.title, statement=args.statement,
                fields=_fields_from_args(args), rationale=args.rationale, actor=args.actor,
            )
        except store.OpportunityError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    action = "criada" if created else "já existia"
    print(f"Oportunidade #{opportunity_id} {action} na investigação #{args.investigation_id}.")
    print("Estado: draft | conclusão do tipo opportunity criada como hipótese.")
    print("O cluster primário e as claims foram vinculados; evidências continuam na cadeia existente.")
    print("Nenhum estado de validação de mercado foi atribuído.")
    print(f"Consulte: python -m intel opportunities show {args.investigation_id} {opportunity_id}")
    return 0


def cmd_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = store.list_opportunities(
                conn, args.investigation_id, status=args.status, include_closed=args.include_closed,
            )
        except store.OpportunityError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhuma oportunidade encontrada na investigação #{args.investigation_id}.")
        return 0
    print(f"Oportunidades — investigação #{args.investigation_id}")
    for row in rows:
        print(
            f"#{row['id']} [{row['status']}] {row['title']} | "
            f"problema primário: {row['primary_cluster_label'] or 'não informado'} | "
            f"clusters: {row['cluster_count']} | conclusão: {row['conclusion_status']}"
        )
    print("ready_for_validation significa pronta para planejar testes, não demanda validada.")
    return 0


def cmd_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            item = store.get_opportunity(conn, args.investigation_id, args.opportunity_id)
            if item is not None:
                competitive_gaps = competitive_store.list_competitor_gaps(
                    conn, args.investigation_id, args.opportunity_id,
                )
                adversarial_review = competitive_store.get_adversarial_review(
                    conn, args.investigation_id, args.opportunity_id,
                )
            else:
                competitive_gaps = []
                adversarial_review = None
        except (store.OpportunityError, competitive_store.CompetitiveError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if item is None:
        print("Oportunidade não encontrada nesta investigação.", file=sys.stderr)
        return 1
    print(f"Oportunidade #{item['id']} — {item['title']}")
    print(
        f"Investigação: #{item['investigation_id']} | estado: {item['status']} | "
        f"conclusão: #{item['conclusion_id']} [{item['conclusion_status']}]"
    )
    print(f"Hipótese sintetizada: {_safe(item['statement'], 1200)}")
    labels = {
        "buyer_hypothesis": "Comprador hipotético",
        "user_hypothesis": "Usuário hipotético",
        "workflow_context_hypothesis": "Fluxo/contexto atual",
        "current_alternatives_hypothesis": "Alternativas atuais / improvisos",
        "solution_hypothesis": "Hipótese de solução",
        "value_proposition_hypothesis": "Proposta de valor hipotética",
        "monetization_hypothesis": "Hipótese de monetização",
        "geography_hypothesis": "Hipótese geográfica",
        "key_assumptions": "Premissas principais",
        "open_questions": "Perguntas em aberto",
        "constraints": "Restrições e riscos conhecidos",
        "notes": "Notas",
    }
    print("\nEstrutura de negócio (campos são hipóteses, salvo indicação explícita):")
    for field, label in labels.items():
        print(f"  {label}: {_safe(item[field], 700) if item[field] else 'não informado'}")
    print("\nProblemas relacionados")
    for cluster in item["clusters"]:
        summary = cluster["summary"]
        print(
            f"  Cluster #{cluster['id']} [{cluster['opportunity_relation']}] "
            f"[{cluster['review_status']}] {cluster['label']}"
        )
        print(f"    Claim #{cluster['claim_id']}: {_safe(cluster['claim_text'], 500)}")
        print(
            f"    Suportes accepted: {summary['support_document_count']} docs/"
            f"{summary['support_content_fingerprint_count']} hashes | "
            f"contradições accepted: {summary['contradiction_document_count']} docs | "
            f"contextos pendentes: {summary['pending_context_document_count']}"
        )
        if cluster["opportunity_rationale"]:
            print(f"    Justificativa do vínculo: {_safe(cluster['opportunity_rationale'], 400)}")
        for evidence in cluster["evidence"]:
            print(
                f"    Evidência #{evidence['evidence_id']} [{evidence['evidence_status']}] "
                f"{evidence['relation']} | doc #{evidence['document_id']} | "
                f"{_safe(evidence['source_name'] or 'fonte desconhecida', 80)}"
            )
            print(f"      {_safe(evidence['title'], 160)} | {_safe(evidence['url'], 200)}")
    if item["history"]:
        print("\nHistórico")
        for event in item["history"]:
            transition = (
                f"{event['previous_status']} -> {event['new_status']}"
                if event["event_type"] == "status_changed" else event["event_type"]
            )
            changed = ", ".join(event["changed_fields"])
            print(
                f"  {transition} | {event['created_at']} | {event['actor']} | "
                f"campos: {changed or '—'} | {_safe(event['reason'], 250)}"
            )
    print("\nLimites de interpretação:")
    print("  - Hipóteses de comprador, solução e monetização não são fatos de mercado.")
    print("  - Evidências são herdadas dos clusters e não são copiadas para outra tabela.")
    print("  - Documentos, autores e domínios distintos não provam independência nem prevalência.")
    print("  - ready_for_validation significa apenas que a hipótese está estruturada para desenhar experimentos.")
    print("  - Esta versão não possui estado 'validated' e não estima disposição a pagar.")
    print("\nAvaliação competitiva")
    if competitive_gaps:
        for gap in competitive_gaps:
            print(
                f"  #{gap['id']} [{gap['review_status']}] {gap['gap_type']} | "
                f"{_safe(gap['competitor_name'], 100)} | escopo: {_safe(gap['scope'], 140)}"
            )
            print(f"    {_safe(gap['statement'], 260)}")
    else:
        print("  Nenhuma avaliação cadastrada. Campo vazio não significa ausência de concorrência.")
    if adversarial_review:
        print(f"\nAnálise adversarial: [{adversarial_review['review_status']}]")
        for field, label in (
            ("alternative_explanations", "Explicações alternativas"),
            ("counterevidence_sought", "Contraevidências a procurar"),
            ("risks", "Riscos"),
            ("dependencies", "Dependências"),
            ("abandonment_conditions", "Condições de abandono"),
        ):
            print(f"  {label}: {_safe(adversarial_review[field], 260) if adversarial_review[field] else 'não informado'}")
    else:
        print("\nAnálise adversarial: ainda não cadastrada.")
    return 0


def cmd_update(args) -> int:
    changes = {}
    if args.title is not None:
        changes["title"] = args.title
    if args.statement is not None:
        changes["statement"] = args.statement
    changes.update(_fields_from_args(args, updating=True))
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = store.update_opportunity(
                conn, investigation_id=args.investigation_id, opportunity_id=args.opportunity_id,
                changes=changes, reason=args.reason, actor=args.actor,
            )
        except store.OpportunityError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if changed:
        print(f"Oportunidade #{args.opportunity_id} atualizada; alteração registrada no histórico.")
    else:
        print(f"Oportunidade #{args.opportunity_id}: nenhum campo mudou; nenhum evento criado.")
    return 0


def cmd_status(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = store.set_opportunity_status(
                conn, investigation_id=args.investigation_id, opportunity_id=args.opportunity_id,
                status=args.status, reason=args.reason, actor=args.actor,
            )
        except store.OpportunityError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if changed:
        print(f"Oportunidade #{args.opportunity_id}: estado atualizado para {args.status}.")
    else:
        print(f"Oportunidade #{args.opportunity_id} já estava em {args.status}; nenhum evento criado.")
    if args.status == "ready_for_validation":
        print("Isso indica prontidão para desenhar experimentos; não significa validação da demanda.")
    return 0


def cmd_cluster_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            created = store.add_related_cluster(
                conn, investigation_id=args.investigation_id, opportunity_id=args.opportunity_id,
                cluster_id=args.cluster_id, relation=args.relation,
                rationale=args.rationale, actor=args.actor,
            )
        except store.OpportunityError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Cluster #{args.cluster_id} {'associado' if created else 'já estava associado'} "
        f"à oportunidade #{args.opportunity_id} como {args.relation}."
    )
    return 0


# --- avaliação competitiva e revisão adversarial (Fase 7.3) -----------------



def cmd_gap_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            gap_id, created = competitive_store.create_competitor_gap(
                conn, investigation_id=args.investigation_id,
                opportunity_id=args.opportunity_id, competitor_id=args.competitor_id,
                gap_type=args.type, scope=args.scope, statement=args.statement,
                competitor_fact_id=args.fact_id, rationale=args.rationale, actor=args.actor,
            )
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Avaliação competitiva #{gap_id} {'criada' if created else 'já existia'}.")
    print(f"Tipo: {args.type} | estado: candidate | oportunidade #{args.opportunity_id}.")
    if args.type == "coverage_unknown":
        print("A cobertura não foi documentada; isso não demonstra ausência da funcionalidade.")
    elif args.type == "documented_limitation":
        print("A limitação aponta para um fato verified; confira escopo, data e fonte original.")
    else:
        print("Necessidade não atendida é uma avaliação delimitada; exige suporte accepted no problema associado.")
    print(f"Consulte: python -m intel opportunities gap show {args.investigation_id} {gap_id}")
    return 0


def cmd_gap_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = competitive_store.list_competitor_gaps(
                conn, args.investigation_id, args.opportunity_id,
            )
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhuma avaliação competitiva para a oportunidade #{args.opportunity_id}.")
        return 0
    print(f"Avaliações competitivas — oportunidade #{args.opportunity_id}")
    for row in rows:
        print(
            f"#{row['id']} [{row['review_status']}] {row['gap_type']} | "
            f"{row['competitor_name']} (#{row['competitor_id']}, {row['competitor_status']}) | "
            f"escopo: {_safe(row['scope'], 100)} | "
            f"supports={row['support_evidence_count']} contradicts={row['contradiction_evidence_count']}"
        )
        print(f"  {_safe(row['statement'], 360)}")
    print("accepted = avaliação humana sustentada dentro do escopo; não prova ausência universal de concorrentes.")
    print("reviewed_unknown = pesquisa revisada, mas a cobertura continua desconhecida.")
    return 0


def cmd_gap_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            item = competitive_store.get_competitor_gap(conn, args.investigation_id, args.gap_id)
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Avaliação competitiva #{item['id']} — {item['competitor_name']}")
    print(
        f"Oportunidade: #{item['opportunity_id']} {item['opportunity_title']} | "
        f"concorrente #{item['competitor_id']} [{item['competitor_classification']}/{item['competitor_status']}]"
    )
    print(f"Tipo: {item['gap_type']} | revisão: {item['review_status']}")
    print(f"Escopo: {_safe(item['scope'], 800)}")
    print(f"Avaliação: {_safe(item['statement'], 1200)}")
    print(f"Justificativa: {_safe(item['rationale'], 1000) if item['rationale'] else 'não informada'}")
    if item['competitor_fact_id'] is not None:
        print(
            f"Fato competitivo: #{item['competitor_fact_id']} [{item['fact_status']}] "
            f"{item['fact_attribute']}: {_safe(item['fact_value'], 600)}"
        )
        for ev in item['fact_evidence']:
            print(
                f"  Fonte do fato — evidência #{ev['evidence_id']} [{ev['evidence_status']}] "
                f"doc #{ev['document_id']} | {_safe(ev['title'], 140)}"
            )
            print(f"    {_safe(ev['url'], 220)}")
    print("Evidências associadas")
    if not item['evidence']:
        print("  nenhuma evidência associada diretamente a esta avaliação")
    for ev in item['evidence']:
        print(
            f"  #{ev['evidence_id']} [{ev['evidence_status']}] {ev['relation']} | "
            f"doc #{ev['document_id']} | {_safe(ev['source_name'] or 'fonte desconhecida', 80)}"
        )
        print(f"    {_safe(ev['title'], 150)} | {_safe(ev['url'], 220)}")
        if ev['rationale']:
            print(f"    Motivo do vínculo: {_safe(ev['rationale'], 240)}")
    if item['history']:
        print("Histórico")
        for ev in item['history']:
            print(
                f"  {ev['event_type']} | {ev['previous_status'] or '—'} -> "
                f"{ev['new_status'] or '—'} | {ev['created_at']} | "
                f"{ev['actor']} | {_safe(ev['reason'], 260)}"
            )
    print("Limites: ausência de informação significa cobertura desconhecida; não declare que o concorrente não oferece algo sem fonte explícita.")
    print("Avaliação aceita não representa validação da oportunidade nem prova de que todos os concorrentes têm a mesma limitação.")
    return 0


def cmd_gap_evidence_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            created = competitive_store.add_gap_evidence(
                conn, investigation_id=args.investigation_id, gap_id=args.gap_id,
                evidence_id=args.evidence_id, relation=args.relation,
                rationale=args.rationale, actor=args.actor,
            )
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Evidência #{args.evidence_id} {'associada' if created else 'já estava associada'} "
        f"à avaliação #{args.gap_id} como {args.relation}."
    )
    if args.relation == "contradicts":
        print("Contraevidência preservada; uma avaliação anteriormente aceita volta a needs_review.")
    return 0


def cmd_gap_review(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = competitive_store.review_competitor_gap(
                conn, investigation_id=args.investigation_id, gap_id=args.gap_id,
                status=args.status, reason=args.reason, reviewer=args.reviewer,
            )
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Avaliação #{args.gap_id}: estado {'atualizado para' if changed else 'já era'} {args.status}."
    )
    if args.status == "reviewed_unknown":
        print("A revisão confirmou apenas que a cobertura continua desconhecida no escopo examinado.")
    elif args.status == "accepted":
        print("A avaliação foi aceita no escopo e com as evidências registradas; não é uma validação de mercado.")
    return 0


def cmd_gap_update(args) -> int:
    changes = {}
    for key in ("scope", "statement", "rationale"):
        value = getattr(args, key)
        if value is not None:
            changes[key] = value
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = competitive_store.update_competitor_gap(
                conn, investigation_id=args.investigation_id, gap_id=args.gap_id,
                changes=changes, reason=args.reason, actor=args.actor,
            )
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Avaliação #{args.gap_id} {'atualizada' if changed else 'sem alterações' }.")
    return 0


def cmd_adversarial_set(args) -> int:
    names = {
        "alternative_explanations": args.alternative_explanations,
        "counterevidence_sought": args.counterevidence_sought,
        "risks": args.risks,
        "dependencies": args.dependencies,
        "abandonment_conditions": args.abandonment_conditions,
    }
    changes = {key: value for key, value in names.items() if value is not None}
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = competitive_store.set_adversarial_review(
                conn, investigation_id=args.investigation_id, opportunity_id=args.opportunity_id,
                changes=changes, reason=args.reason, actor=args.actor,
            )
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Análise adversarial da oportunidade #{args.opportunity_id} "
        f"{'atualizada' if changed else 'sem alterações'}."
    )
    print("Alterar campos após uma revisão concluída reabre o registro como needs_review.")
    return 0


def cmd_adversarial_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            item = competitive_store.get_adversarial_review(
                conn, args.investigation_id, args.opportunity_id,
            )
            # Oportunidade é validada mesmo quando a análise ainda não existe.
            if item is None:
                store.get_opportunity(conn, args.investigation_id, args.opportunity_id)
        except (competitive_store.CompetitiveError, store.OpportunityError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if item is None:
        print(f"Análise adversarial ainda não cadastrada para oportunidade #{args.opportunity_id}.")
        return 0
    print(f"Análise adversarial — oportunidade #{args.opportunity_id} [{item['review_status']}]")
    labels = {
        "alternative_explanations": "Explicações alternativas",
        "counterevidence_sought": "Contraevidências a procurar",
        "risks": "Riscos",
        "dependencies": "Dependências",
        "abandonment_conditions": "Condições para abandonar",
    }
    for field, label in labels.items():
        print(f"{label}: {_safe(item[field], 1400) if item[field] else 'não informado'}")
    print(f"Motivo da revisão: {_safe(item['review_reason'], 500) if item['review_reason'] else 'não informado'}")
    if item['history']:
        print("Histórico")
        for event in item['history']:
            print(
                f"  {event['event_type']} | {event['previous_status'] or '—'} -> "
                f"{event['new_status'] or '—'} | {event['created_at']} | "
                f"campos: {', '.join(event['changed_fields']) or '—'} | {_safe(event['reason'], 240)}"
            )
    print("Reviewed significa que a análise adversarial foi preenchida e examinada; não aprova a oportunidade.")
    return 0


def cmd_adversarial_review(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = competitive_store.review_adversarial_review(
                conn, investigation_id=args.investigation_id, opportunity_id=args.opportunity_id,
                status=args.status, reason=args.reason, reviewer=args.reviewer,
            )
        except competitive_store.CompetitiveError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Análise adversarial da oportunidade #{args.opportunity_id}: "
        f"{'estado atualizado para' if changed else 'já estava em'} {args.status}."
    )
    if args.status == "reviewed":
        print("Checklist adversarial concluído; nenhuma validação de mercado foi atribuída.")
    return 0

def _add_hypothesis_fields(parser, *, updating=False):
    definitions = (
        ("buyer_hypothesis", "buyer-hypothesis", "comprador/pagador hipotético"),
        ("user_hypothesis", "user-hypothesis", "usuário da solução hipotético"),
        ("workflow_context_hypothesis", "workflow", "descrição do fluxo/contexto atual"),
        ("current_alternatives_hypothesis", "alternatives", "alternativas e improvisos atuais"),
        ("solution_hypothesis", "solution", "solução que merece ser testada"),
        ("value_proposition_hypothesis", "value-proposition", "benefício/resultado esperado"),
        ("monetization_hypothesis", "monetization", "hipótese de cobrança/receita"),
        ("geography_hypothesis", "geography", "mercado geográfico hipotético"),
        ("key_assumptions", "assumptions", "premissas ainda não comprovadas"),
        ("open_questions", "questions", "perguntas que precisam de resposta"),
        ("constraints", "constraints", "restrições e riscos conhecidos"),
        ("notes", "notes", "notas livres"),
    )
    for dest, option, help_text in definitions:
        parser.add_argument(
            f"--{option}", dest=dest, default=None if updating else "", help=help_text,
        )


def register(sub) -> None:
    root = sub.add_parser(
        "opportunities", aliases=["opportunity"],
        help="registrar e estruturar hipóteses de oportunidade",
    )
    actions = root.add_subparsers(dest="opportunity_action", metavar="ação", required=True)

    create = actions.add_parser("create", help="cria oportunidade a partir de um cluster primário")
    create.add_argument("investigation_id", type=int)
    create.add_argument("cluster_id", type=int)
    create.add_argument("--title", default="", help="título da oportunidade (padrão: rótulo do cluster)")
    create.add_argument("--statement", required=True, help="síntese da hipótese de oportunidade; não é conclusão validada")
    create.add_argument("--rationale", default="", help="por que o cluster é o problema primário")
    create.add_argument("--actor", default="local_user")
    _add_hypothesis_fields(create)
    create.set_defaults(func=cmd_create)

    listing = actions.add_parser("list", help="lista oportunidades da investigação")
    listing.add_argument("investigation_id", type=int)
    listing.add_argument("--status", choices=sorted(store.OPPORTUNITY_STATUSES))
    listing.add_argument("--include-closed", action="store_true")
    listing.set_defaults(func=cmd_list)

    show = actions.add_parser("show", help="mostra a oportunidade e seus clusters/fontes")
    show.add_argument("investigation_id", type=int)
    show.add_argument("opportunity_id", type=int)
    show.set_defaults(func=cmd_show)

    update = actions.add_parser("update", help="atualiza campos hipotéticos e registra histórico")
    update.add_argument("investigation_id", type=int)
    update.add_argument("opportunity_id", type=int)
    update.add_argument("--title")
    update.add_argument("--statement", help="atualiza o texto da conclusão-opportunity")
    update.add_argument("--reason", default="")
    update.add_argument("--actor", default="local_user")
    _add_hypothesis_fields(update, updating=True)
    update.set_defaults(func=cmd_update)

    status = actions.add_parser("status", help="muda o estágio da oportunidade sem declarar validação")
    status.add_argument("investigation_id", type=int)
    status.add_argument("opportunity_id", type=int)
    status.add_argument("--status", choices=sorted(store.OPPORTUNITY_STATUSES), required=True)
    status.add_argument("--reason", default="")
    status.add_argument("--actor", default="local_user")
    status.set_defaults(func=cmd_status)

    cluster = actions.add_parser("cluster", help="associa outro problema à oportunidade")
    cluster_actions = cluster.add_subparsers(dest="cluster_action", required=True)
    add = cluster_actions.add_parser("add", help="adiciona um cluster relacionado ou adjacente")
    add.add_argument("investigation_id", type=int)
    add.add_argument("opportunity_id", type=int)
    add.add_argument("cluster_id", type=int)
    add.add_argument("--relation", choices=sorted(store.CLUSTER_RELATIONS), required=True)
    add.add_argument("--rationale", default="")
    add.add_argument("--actor", default="local_user")
    add.set_defaults(func=cmd_cluster_add)

    gap = actions.add_parser("gap", help="registra lacunas competitivas com escopo e evidências")
    gap_actions = gap.add_subparsers(dest="gap_action", required=True)
    gap_add = gap_actions.add_parser("add", help="cria uma avaliação competitiva candidata")
    gap_add.add_argument("investigation_id", type=int)
    gap_add.add_argument("opportunity_id", type=int)
    gap_add.add_argument("competitor_id", type=int)
    gap_add.add_argument("--type", choices=sorted(competitive_store.GAP_TYPES), required=True)
    gap_add.add_argument("--scope", required=True, help="segmento, necessidade ou dimensão comparada")
    gap_add.add_argument("--statement", required=True, help="avaliação delimitada; evite afirmar ausência sem fonte")
    gap_add.add_argument("--fact-id", type=int, help="fato limitation verified, obrigatório para documented_limitation")
    gap_add.add_argument("--rationale", default="")
    gap_add.add_argument("--actor", default="local_user")
    gap_add.set_defaults(func=cmd_gap_add)

    gap_list = gap_actions.add_parser("list", help="lista avaliações da oportunidade")
    gap_list.add_argument("investigation_id", type=int)
    gap_list.add_argument("opportunity_id", type=int)
    gap_list.set_defaults(func=cmd_gap_list)

    gap_show = gap_actions.add_parser("show", help="mostra fontes, fatos e histórico da avaliação")
    gap_show.add_argument("investigation_id", type=int)
    gap_show.add_argument("gap_id", type=int)
    gap_show.set_defaults(func=cmd_gap_show)

    gap_update = gap_actions.add_parser("update", help="refina escopo, formulação ou justificativa")
    gap_update.add_argument("investigation_id", type=int)
    gap_update.add_argument("gap_id", type=int)
    gap_update.add_argument("--scope")
    gap_update.add_argument("--statement")
    gap_update.add_argument("--rationale")
    gap_update.add_argument("--reason", default="")
    gap_update.add_argument("--actor", default="local_user")
    gap_update.set_defaults(func=cmd_gap_update)

    gap_evidence = gap_actions.add_parser("evidence", help="associa evidências de suporte, contradição ou contexto")
    gap_evidence_actions = gap_evidence.add_subparsers(dest="gap_evidence_action", required=True)
    gap_evidence_add = gap_evidence_actions.add_parser("add")
    gap_evidence_add.add_argument("investigation_id", type=int)
    gap_evidence_add.add_argument("gap_id", type=int)
    gap_evidence_add.add_argument("evidence_id", type=int)
    gap_evidence_add.add_argument("--relation", choices=sorted(competitive_store.GAP_EVIDENCE_RELATIONS), required=True)
    gap_evidence_add.add_argument("--rationale", default="")
    gap_evidence_add.add_argument("--actor", default="local_user")
    gap_evidence_add.set_defaults(func=cmd_gap_evidence_add)

    gap_review = gap_actions.add_parser("review", help="revisa a avaliação sem validar a oportunidade")
    gap_review.add_argument("investigation_id", type=int)
    gap_review.add_argument("gap_id", type=int)
    gap_review.add_argument("--status", choices=sorted(competitive_store.GAP_STATUSES), required=True)
    gap_review.add_argument("--reason", required=True)
    gap_review.add_argument("--reviewer", default="local_user")
    gap_review.set_defaults(func=cmd_gap_review)

    adversarial = actions.add_parser("adversarial", help="registra explicações alternativas, riscos e condições de abandono")
    adversarial_actions = adversarial.add_subparsers(dest="adversarial_action", required=True)
    adversarial_set = adversarial_actions.add_parser("set", help="cria ou atualiza a análise adversarial")
    adversarial_set.add_argument("investigation_id", type=int)
    adversarial_set.add_argument("opportunity_id", type=int)
    adversarial_set.add_argument("--alternative-explanations")
    adversarial_set.add_argument("--counterevidence-sought")
    adversarial_set.add_argument("--risks")
    adversarial_set.add_argument("--dependencies")
    adversarial_set.add_argument("--abandonment-conditions")
    adversarial_set.add_argument("--reason", default="")
    adversarial_set.add_argument("--actor", default="local_user")
    adversarial_set.set_defaults(func=cmd_adversarial_set)

    adversarial_show = adversarial_actions.add_parser("show", help="mostra análise adversarial e histórico")
    adversarial_show.add_argument("investigation_id", type=int)
    adversarial_show.add_argument("opportunity_id", type=int)
    adversarial_show.set_defaults(func=cmd_adversarial_show)

    adversarial_review = adversarial_actions.add_parser("review", help="marca análise como draft, needs_review ou reviewed")
    adversarial_review.add_argument("investigation_id", type=int)
    adversarial_review.add_argument("opportunity_id", type=int)
    adversarial_review.add_argument("--status", choices=sorted(competitive_store.ADVERSARIAL_STATUSES), required=True)
    adversarial_review.add_argument("--reason", default="")
    adversarial_review.add_argument("--reviewer", default="local_user")
    adversarial_review.set_defaults(func=cmd_adversarial_review)

    cli_experiments.register(actions)

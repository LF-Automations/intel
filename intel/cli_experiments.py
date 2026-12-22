"""CLI de experimentos de validação vinculados a oportunidades."""

import contextlib
import sys

from intel.opportunities import experiments as experiment_store
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _safe(value, limit=320):
    text = " ".join(sanitize_terminal(str(value or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cmd_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            experiment_id = experiment_store.create_experiment(
                conn, investigation_id=args.investigation_id, opportunity_id=args.opportunity_id,
                title=args.title, hypothesis=args.hypothesis, audience=args.audience,
                method=args.method, success_criteria=args.success_criteria,
                failure_criteria=args.failure_criteria, target_sample=args.target_sample,
                actor=args.actor,
            )
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Experimento #{experiment_id} criado na oportunidade #{args.opportunity_id}.")
    print("Estado: draft | nenhuma validação de mercado foi atribuída.")
    print(f"Próximo passo: python -m intel opportunities experiment status {args.investigation_id} {experiment_id} --status planned")
    return 0


def cmd_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = experiment_store.list_experiments(
                conn, args.investigation_id, args.opportunity_id, status=args.status,
            )
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhum experimento encontrado para a oportunidade #{args.opportunity_id}.")
        return 0
    print(f"Experimentos — oportunidade #{args.opportunity_id} | investigação #{args.investigation_id}")
    for row in rows:
        print(
            f"#{row['id']} [{row['status']}] {row['title']} | "
            f"observações: {row['observation_count']} | resultado: {row['result'] or 'não concluído'}"
        )
    print("Resultados são avaliações humanas das observações, não prova automática de demanda.")
    return 0


def cmd_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            item = experiment_store.get_experiment(conn, args.investigation_id, args.experiment_id)
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if item is None:
        print("Experimento não encontrado nesta investigação.", file=sys.stderr)
        return 1
    print(f"Experimento #{item['id']} — {item['title']}")
    print(
        f"Investigação: #{item['investigation_id']} | oportunidade: #{item['opportunity_id']} | "
        f"estado: {item['status']}"
    )
    print(f"Hipótese: {_safe(item['hypothesis'], 1000)}")
    print(f"Público-alvo: {_safe(item['audience'], 700)}")
    print(f"Método: {_safe(item['method'], 700)}")
    print(f"Critério de sucesso: {_safe(item['success_criteria'], 700)}")
    print(f"Critério de fracasso: {_safe(item['failure_criteria'], 700)}")
    print(f"Amostra pretendida: {item['target_sample'] if item['target_sample'] is not None else 'não definida'}")
    if item["result"]:
        print(f"Resultado: {item['result']} | {_safe(item['result_summary'], 1000)}")
    print("\nObservações")
    if not item["observations"]:
        print("  Nenhuma observação registrada.")
    for observation in item["observations"]:
        print(
            f"  Observação #{observation['id']} [{observation['observation_type']}] "
            f"{observation['observed_at']} | quantidade: {observation['quantity']}"
        )
        print(f"    {_safe(observation['summary'], 1000)}")
        if observation["interpretation"]:
            print(f"    Interpretação: {_safe(observation['interpretation'], 700)}")
        for evidence in observation["evidence"]:
            print(
                f"    Evidência #{evidence['evidence_id']} [{evidence['review_status']}] "
                f"{evidence['relation']} | doc #{evidence['document_id']} | "
                f"{_safe(evidence['source_name'] or 'fonte desconhecida', 80)}"
            )
            print(f"      {_safe(evidence['excerpt'], 400)}")
    print("\nHistórico")
    for event in item["history"]:
        transition = (
            f"{event['previous_status']} -> {event['new_status']}"
            if event["event_type"] == "status_changed" else event["event_type"]
        )
        print(
            f"  {transition} | {event['created_at']} | {event['actor']} | "
            f"{', '.join(event['changed_fields']) or '—'} | {_safe(event['reason'], 220)}"
        )
    print("\nLimites: observações não alteram a revisão de evidências nem o estado da oportunidade.")
    print("A relação com uma evidência não a aceita automaticamente; consulte evidence review.")
    return 0


def cmd_update(args) -> int:
    changes = {}
    for field in (
        "title", "hypothesis", "audience", "method", "success_criteria", "failure_criteria",
    ):
        value = getattr(args, field, None)
        if value is not None:
            changes[field] = value
    if args.target_sample is not None:
        changes["target_sample"] = args.target_sample
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = experiment_store.update_experiment(
                conn, investigation_id=args.investigation_id, experiment_id=args.experiment_id,
                changes=changes, reason=args.reason, actor=args.actor,
            )
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if changed:
        print(f"Experimento #{args.experiment_id} atualizado; snapshot registrado no histórico.")
    else:
        print(f"Experimento #{args.experiment_id}: nenhum campo mudou; nenhum evento criado.")
    return 0


def cmd_status(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            changed = experiment_store.set_experiment_status(
                conn, investigation_id=args.investigation_id, experiment_id=args.experiment_id,
                status=args.status, reason=args.reason, result=args.result,
                result_summary=args.result_summary, actor=args.actor,
            )
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Experimento #{args.experiment_id}: "
        f"{'estado atualizado para' if changed else 'já estava em'} {args.status}."
    )
    if args.status == "completed":
        print("Resultado registrado como avaliação humana; isso não declara a oportunidade validada.")
    return 0


def cmd_observation_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            observation_id = experiment_store.add_observation(
                conn, investigation_id=args.investigation_id, experiment_id=args.experiment_id,
                observation_type=args.type, summary=args.summary, observed_at=args.observed_at,
                quantity=args.quantity, interpretation=args.interpretation, actor=args.actor,
            )
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Observação #{observation_id} registrada no experimento #{args.experiment_id}.")
    print("Registre os fatos de forma anonimizada; não inclua nomes, telefones ou e-mails desnecessários.")
    return 0


def cmd_observation_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = experiment_store.list_observations(
                conn, args.investigation_id, args.experiment_id,
            )
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhuma observação no experimento #{args.experiment_id}.")
        return 0
    for row in rows:
        print(
            f"#{row['id']} [{row['observation_type']}] {row['observed_at']} "
            f"| quantidade: {row['quantity']} | evidências: {len(row['evidence'])}"
        )
        print(f"  {_safe(row['summary'], 700)}")
        for evidence in row["evidence"]:
            print(
                f"  Evidência #{evidence['evidence_id']} [{evidence['review_status']}] "
                f"{evidence['relation']} | documento #{evidence['document_id']}"
            )
    print("Tipos de interação são distintos: reclamação, entrevista, pedido de demo, piloto, uso, intenção e pagamento.")
    return 0


def cmd_observation_evidence_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            created = experiment_store.add_observation_evidence(
                conn, investigation_id=args.investigation_id, experiment_id=args.experiment_id,
                observation_id=args.observation_id, evidence_id=args.evidence_id,
                relation=args.relation, rationale=args.rationale, actor=args.actor,
            )
        except experiment_store.ExperimentError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(
        f"Evidência #{args.evidence_id} {'vinculada' if created else 'já estava vinculada'} "
        f"à observação #{args.observation_id} ({args.relation})."
    )
    print("O status da evidência não foi alterado.")
    return 0


def register(opportunity_actions) -> None:
    root = opportunity_actions.add_parser(
        "experiment", help="planejar experimentos e registrar observações verificáveis",
    )
    actions = root.add_subparsers(dest="experiment_action", metavar="ação", required=True)

    add = actions.add_parser("add", help="cria um experimento em draft")
    add.add_argument("investigation_id", type=int)
    add.add_argument("opportunity_id", type=int)
    add.add_argument("--title", required=True)
    add.add_argument("--hypothesis", required=True)
    add.add_argument("--audience", required=True)
    add.add_argument("--method", required=True)
    add.add_argument("--success-criteria", required=True)
    add.add_argument("--failure-criteria", required=True)
    add.add_argument("--target-sample", type=int)
    add.add_argument("--actor", default="local_user")
    add.set_defaults(func=cmd_add)

    listing = actions.add_parser("list", help="lista experimentos de uma oportunidade")
    listing.add_argument("investigation_id", type=int)
    listing.add_argument("opportunity_id", type=int)
    listing.add_argument("--status", choices=sorted(experiment_store.EXPERIMENT_STATUSES))
    listing.set_defaults(func=cmd_list)

    show = actions.add_parser("show", help="mostra experimento, observações, evidências e histórico")
    show.add_argument("investigation_id", type=int)
    show.add_argument("experiment_id", type=int)
    show.set_defaults(func=cmd_show)

    update = actions.add_parser("update", help="edita campos enquanto draft ou planned")
    update.add_argument("investigation_id", type=int)
    update.add_argument("experiment_id", type=int)
    update.add_argument("--title")
    update.add_argument("--hypothesis")
    update.add_argument("--audience")
    update.add_argument("--method")
    update.add_argument("--success-criteria")
    update.add_argument("--failure-criteria")
    update.add_argument("--target-sample", type=int)
    update.add_argument("--reason", default="")
    update.add_argument("--actor", default="local_user")
    update.set_defaults(func=cmd_update)

    status = actions.add_parser("status", help="avança ou encerra o ciclo do experimento")
    status.add_argument("investigation_id", type=int)
    status.add_argument("experiment_id", type=int)
    status.add_argument("--status", choices=sorted(experiment_store.EXPERIMENT_STATUSES), required=True)
    status.add_argument("--reason", default="")
    status.add_argument("--result", choices=sorted(experiment_store.EXPERIMENT_RESULTS))
    status.add_argument("--result-summary", default="")
    status.add_argument("--actor", default="local_user")
    status.set_defaults(func=cmd_status)

    observation = actions.add_parser("observation", help="registra e consulta observações do experimento")
    observation_actions = observation.add_subparsers(dest="observation_action", metavar="ação", required=True)
    obs_add = observation_actions.add_parser("add", help="adiciona observação durante experimento running")
    obs_add.add_argument("investigation_id", type=int)
    obs_add.add_argument("experiment_id", type=int)
    obs_add.add_argument("--type", choices=sorted(experiment_store.OBSERVATION_TYPES), required=True)
    obs_add.add_argument("--summary", required=True)
    obs_add.add_argument("--observed-at", help="YYYY-MM-DD ou ISO 8601; padrão: agora em UTC")
    obs_add.add_argument("--quantity", type=int, default=1, help="quantidade representada por este registro (padrão: 1)")
    obs_add.add_argument("--interpretation", default="")
    obs_add.add_argument("--actor", default="local_user")
    obs_add.set_defaults(func=cmd_observation_add)

    obs_list = observation_actions.add_parser("list", help="lista observações e evidências vinculadas")
    obs_list.add_argument("investigation_id", type=int)
    obs_list.add_argument("experiment_id", type=int)
    obs_list.set_defaults(func=cmd_observation_list)

    evidence = observation_actions.add_parser("evidence", help="vincula evidência existente a uma observação")
    evidence_actions = evidence.add_subparsers(dest="observation_evidence_action", required=True)
    evidence_add = evidence_actions.add_parser("add", help="associa evidência sem alterar seu status")
    evidence_add.add_argument("investigation_id", type=int)
    evidence_add.add_argument("experiment_id", type=int)
    evidence_add.add_argument("observation_id", type=int)
    evidence_add.add_argument("evidence_id", type=int)
    evidence_add.add_argument("--relation", choices=sorted(experiment_store.OBSERVATION_EVIDENCE_RELATIONS), required=True)
    evidence_add.add_argument("--rationale", default="")
    evidence_add.add_argument("--actor", default="local_user")
    evidence_add.set_defaults(func=cmd_observation_evidence_add)

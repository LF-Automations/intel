"""Comandos para cadastro, revisão e comparação de concorrentes."""

import contextlib
import json
import os
import sys

from intel import governance
from intel.competitors import compare, discovery, market_discovery, store
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _safe(value, limit=240):
    text = " ".join(sanitize_terminal(str(value or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cmd_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            result = store.add_competitor(
                conn, investigation_id=args.investigation_id, name=args.name,
                domain=args.domain, classification=args.classification,
                confidence=args.confidence, rationale=args.rationale,
            )
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    competitor = result["competitor"]
    relation = result["relation"]
    print(f"Concorrente #{competitor['id']} — {_safe(competitor['name'])}")
    print(f"Investigação: #{relation['investigation_id']} | classificação: {relation['classification']}")
    print(f"Revisão: {relation['review_status']} | confiança inicial: {relation['confidence']:.2f}")
    print("Cadastro inicial é candidato; associe evidências antes de confirmar.")
    print(f"Consulte: python -m intel competitors show {args.investigation_id} {competitor['id']}")
    return 0


def cmd_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = store.list_competitors(
                conn, args.investigation_id, include_rejected=args.include_rejected
            )
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print(f"Nenhum concorrente cadastrado na investigação #{args.investigation_id}.")
        return 0
    print(f"Concorrentes da investigação #{args.investigation_id}:")
    for row in rows:
        domain = row["primary_domain"] or "domínio não informado"
        print(
            f"#{row['competitor_id']} [{row['review_status']}] {row['classification']} "
            f"| confiança {row['confidence']:.2f} | {_safe(row['name'])} | {_safe(domain, 120)}"
        )
    return 0


def cmd_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            profile = store.get_competitor(conn, args.investigation_id, args.competitor_id)
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if profile is None:
        print("Concorrente não encontrado nesta investigação.", file=sys.stderr)
        return 1
    rel = profile["relation"]
    print(f"#{rel['competitor_id']} — {_safe(rel['name'])}")
    print(f"Domínio: {_safe(rel['primary_domain'] or 'não informado')}")
    print(
        f"Classificação: {rel['classification']} | revisão: {rel['review_status']} "
        f"| confiança: {rel['confidence']:.2f}"
    )
    print(f"Justificativa: {_safe(rel['rationale'] or 'não informada', 500)}")
    print("Aliases: " + (", ".join(_safe(row["alias"], 100) for row in profile["aliases"]) or "nenhum"))
    print("\nPáginas e interpretações da descoberta:")
    if not profile.get("pages"):
        print("  Nenhuma página estruturada pela descoberta automática.")
    for page in profile["pages"]:
        print(
            f"  Página #{page['id']} [{page['review_status']}] "
            f"| oportunidade: {_safe(page['opportunity_title'], 100)}"
        )
        print(
            f"    Identidade sugerida: {_safe(page['identity_candidate'], 100)} "
            f"(base: {page['identity_basis']}); cadastro atual: {_safe(rel['name'], 100)}"
        )
        print(
            f"    Tipo: {page['page_type']} | fluxo provável: {page['business_flow']} "
            f"| aderência lexical: {page['relevance_score']} | evidências da página: {page['evidence_count']}"
        )
        if page["page_label"]:
            print(f"    Rótulo da página (não é produto confirmado): {_safe(page['page_label'], 140)}")
        print(f"    Título: {_safe(page['document_title'], 180)}")
        print(f"    URL: {_safe(page['url'], 220)}")
        print(f"    Interpretação: {_safe(page['rationale'], 300)}")
    print("\nEvidências da classificação:")
    if not profile["evidence"]:
        print("  Nenhuma evidência associada.")
    for row in profile["evidence"]:
        print(
            f"  Evidência #{row['evidence_id']} [{row['evidence_status']}] {row['relation']} "
            f"| {_safe(row['source_name'] or 'fonte desconhecida', 100)} "
            f"| {_safe(row['url'], 180)}"
        )
        print(f"    {_safe(row['excerpt'], 300)}")
    print("\nFatos e observações:")
    if not profile["facts"]:
        print("  Nenhuma observação estruturada.")
    for fact in profile["facts"]:
        price = ""
        if fact["amount"] is not None:
            price = f" | {fact['amount']:g} {fact['currency']} {fact['billing_period'] or ''}".rstrip()
        print(
            f"  Fato #{fact['id']} [{fact['review_status']}] {fact['attribute']}: "
            f"{_safe(fact['value'], 300)}{price}"
        )
        for evidence in fact["evidence"]:
            print(
                f"    Evidência #{evidence['evidence_id']} [{evidence['evidence_status']}] "
                f"{evidence['relation']} | {_safe(evidence['source_name'] or 'fonte desconhecida', 100)} "
                f"| {_safe(evidence['url'], 160)}"
            )
    return 0


def cmd_mentions(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            rows = discovery.find_mentions(
                conn, args.investigation_id, args.competitor_id, limit=args.limit
            )
        except (store.CompetitorError, discovery.DiscoveryError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if not rows:
        print("Nenhuma menção lexical encontrada no corpus local desta investigação.")
        print("Isso não prova que a empresa não foi mencionada fora das fontes coletadas.")
        return 0
    print(f"Menções candidatas: {len(rows)} | investigação #{args.investigation_id}")
    for item in rows:
        doc = item["document"]
        print(
            f"\nDocumento #{doc['id']} | {_safe(doc['published_at'] or 'data desconhecida')} "
            f"| {_safe(doc['source_name'] or doc['provider'], 100)}"
        )
        print(f"  {_safe(doc['title'] or '(sem título)', 180)}")
        print(f"  {_safe(doc['url'], 240)}")
        print("  Alias encontrado: " + ", ".join(_safe(alias, 100) for alias in item["matched_aliases"]))
        if item["evidence"]:
            print("  Evidências existentes: " + ", ".join(
                f"#{ev['id']} [{ev['review_status']}] {ev['evidence_type']}" for ev in item["evidence"]
            ))
        else:
            print("  Sem evidência extraída para este documento; revise a fonte antes de registrar um fato.")
    print("\nCorrespondência lexical é apenas pista, não confirmação de concorrência nem de atributo.")
    return 0


def cmd_add_evidence(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            created = store.add_relation_evidence(
                conn, investigation_id=args.investigation_id,
                competitor_id=args.competitor_id, evidence_id=args.evidence_id,
                relation=args.relation, rationale=args.rationale,
            )
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(("Evidência associada." if created else "Essa relação já existia.") +
          f" Concorrente #{args.competitor_id}, evidência #{args.evidence_id}, relação {args.relation}.")
    return 0


def cmd_review(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            store.review_competitor(
                conn, investigation_id=args.investigation_id,
                competitor_id=args.competitor_id, status=args.status,
            )
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Concorrente #{args.competitor_id}: estado atualizado para {args.status}.")
    return 0


def cmd_fact_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            fact_id = store.add_fact(
                conn, investigation_id=args.investigation_id,
                competitor_id=args.competitor_id, attribute=args.attribute,
                value=args.value, evidence_ids=args.evidence,
                amount=args.amount, currency=args.currency,
                billing_period=args.period, confidence=args.confidence,
                notes=args.notes,
            )
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Fato candidato #{fact_id} registrado para o concorrente #{args.competitor_id}.")
    print("Ele permanece como candidate até revisão humana e associação de evidência aceita.")
    return 0


def cmd_fact_evidence(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            created = store.add_fact_evidence(
                conn, fact_id=args.fact_id, investigation_id=args.investigation_id,
                evidence_id=args.evidence_id, relation=args.relation,
                rationale=args.rationale,
            )
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(("Evidência associada ao fato." if created else "Essa relação já existia.") +
          f" Fato #{args.fact_id}, evidência #{args.evidence_id}, relação {args.relation}.")
    return 0


def cmd_fact_review(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            store.review_fact(
                conn, investigation_id=args.investigation_id,
                fact_id=args.fact_id, status=args.status,
            )
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"Fato #{args.fact_id}: estado atualizado para {args.status}.")
    return 0


def _display_fact(fact: dict) -> str:
    text = _safe(fact["value"], 180)
    if fact["amount"] is not None:
        text += f" ({fact['amount']:g} {fact['currency']} {fact['billing_period'] or ''})"
    refs = ", ".join(f"#{item}" for item in fact["evidence_ids"])
    return f"[{fact['status']}] {text} — evidências {refs or 'não informadas'}"


def cmd_compare(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            result = compare.build_matrix(conn, args.investigation_id)
        except store.CompetitorError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    competitors = list(result["competitors"].values())
    if not competitors:
        print(f"Nenhum concorrente cadastrado na investigação #{args.investigation_id}.")
        return 0
    print(f"Matriz competitiva — investigação #{args.investigation_id}")
    for item in competitors:
        comp = item["competitor"]
        print(f"\n{_safe(comp['name'])} (#{comp['competitor_id']}) — {comp['classification']} / {comp['review_status']}")
        for attr, label in result["attributes"].items():
            values = item["attributes"][attr]
            if values:
                for fact in values:
                    print(f"  {label}: {_display_fact(fact)}")
            else:
                print(f"  {label}: Não documentado")
    coverage = result["coverage"]
    ratio = 100 * coverage["ratio"]
    print(f"\nCobertura: {coverage['documented_cells']}/{coverage['total_cells']} campos documentados ({ratio:.1f}%).")
    for note in result["limitations"]:
        print(f"- Limitação: {_safe(note, 300)}")
    return 0


def _print_research_plan(
    title: str, queries: list[dict], *, max_results: int,
    profile_candidates: int | None = None, profile_queries_per_candidate: int = 5,
) -> None:
    print(title)
    print(f"Consultas de descoberta: {len(queries)} | resultados máximos por consulta: {max_results}")
    profile_budget = 0
    if profile_candidates is not None:
        profile_budget = profile_candidates * profile_queries_per_candidate
        print(
            f"Pesquisa de perfil: até {profile_candidates} candidato(s) x "
            f"{profile_queries_per_candidate} consultas = até {profile_budget} consultas adicionais."
        )
    print(
        f"Custo local máximo previsto: até {len(queries) + profile_budget} crédito(s) Tavily; "
        "busca basic, sem extração de página."
    )
    for index, item in enumerate(queries, 1):
        print(f"\n{index:02d}. {item['kind']}")
        print(f"    { _safe(item['query'], 400) }")
    print("\nSomente os textos das consultas serão enviados ao Tavily; arquivos e banco local não são enviados.")
    print("Os snippets serão salvos como evidências needs_review. Candidatos não serão confirmados automaticamente.")


def _check_tavily_ready(conn) -> str | None:
    if not governance.is_enabled(conn, "tavily"):
        return "Tavily não autorizado. Execute: python -m intel provider enable tavily"
    if not os.environ.get("TAVILY_API_KEY", "").strip():
        return "A chave não está no ambiente. Defina TAVILY_API_KEY antes de executar a pesquisa."
    return None


def _confirm_external_execution(*, yes: bool) -> bool:
    if yes:
        return True
    try:
        answer = input("Digite EXECUTAR para enviar estas consultas ao Tavily: ").strip()
    except EOFError:
        answer = ""
    if answer != "EXECUTAR":
        print("Execução cancelada. Nenhuma consulta externa foi feita.")
        return False
    return True


def cmd_discover(args) -> int:
    if args.yes and not args.execute:
        print("--yes só pode ser usado junto com --execute.", file=sys.stderr)
        return 1
    if not 1 <= args.max_results <= 20:
        print("--max-results precisa estar entre 1 e 20.", file=sys.stderr)
        return 1
    if not 0 <= args.research_candidates <= 5:
        print("--research-candidates precisa estar entre 0 e 5.", file=sys.stderr)
        return 1
    with contextlib.closing(abrir_banco()) as conn:
        try:
            queries = market_discovery.build_discovery_queries(
                conn, args.investigation_id, args.opportunity_id, max_queries=args.max_queries,
            )
        except market_discovery.MarketDiscoveryError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        _print_research_plan(
            f"Descoberta automática de concorrentes — oportunidade #{args.opportunity_id}",
            queries, max_results=args.max_results,
            profile_candidates=args.research_candidates,
        )
        if not args.execute:
            print("\nPrévia apenas. Para executar, acrescente --execute (e autorize Tavily previamente).")
            return 0
        not_ready = _check_tavily_ready(conn)
        if not_ready:
            print(not_ready, file=sys.stderr)
            return 1
        if not _confirm_external_execution(yes=args.yes):
            return 1
        try:
            summary = market_discovery.execute_competitor_discovery(
                conn, args.investigation_id, args.opportunity_id,
                max_queries=args.max_queries, max_results=args.max_results,
            )
        except market_discovery.MarketDiscoveryError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        candidate_rows = {
            row["competitor_id"]: row
            for row in store.list_competitors(conn, args.investigation_id)
        }
        # A ordem de pesquisa é a relevância calculada para esta oportunidade,
        # nunca a ordenação alfabética global de list_competitors().
        candidate_order = summary.get("candidate_ids", [])
        candidates = [candidate_rows[item] for item in candidate_order if item in candidate_rows]
        researched = []
        for candidate in candidates[:args.research_candidates]:
            try:
                profile_summary = market_discovery.execute_competitor_research(
                    conn, args.investigation_id, candidate["competitor_id"],
                    max_queries=5, max_results=min(args.max_results, 6),
                )
            except market_discovery.MarketDiscoveryError as exc:
                researched.append((candidate["competitor_id"], None, str(exc)))
                break  # Falha parcial: para lote e preserva o que já foi persistido.
            researched.append((candidate["competitor_id"], profile_summary, None))
    print("\nDescoberta concluída")
    print(f"Consultas concluídas: {summary['queries_completed']} | resultados: {summary['results']}")
    print(f"Search runs: {', '.join('#'+str(item) for item in summary['search_run_ids']) or 'nenhum'}")
    print(f"Evidências criadas/reutilizadas: {len(summary['evidence_ids'])}")
    print(f"Candidatos encontrados: {len(summary['candidate_ids'])}")
    rankings = {item["competitor_id"]: item for item in summary.get("candidate_rankings", [])}
    for row in candidates:
        ranking = rankings.get(row["competitor_id"], {})
        score = ranking.get("score")
        score_label = f" | aderência lexical={score}" if score is not None else ""
        identity = ranking.get("identity_candidate")
        identity_label = (
            f" | identidade sugerida={_safe(identity, 100)}"
            if identity and identity.casefold() != row["name"].casefold() else ""
        )
        flow = ranking.get("business_flow")
        flow_label = f" | fluxo provável={flow}" if flow else ""
        page_type = ranking.get("page_type")
        page_label = f" | página={page_type}" if page_type else ""
        print(
            f"  Concorrente candidato #{row['competitor_id']}: {_safe(row['name'])} "
            f"| {row['primary_domain'] or 'domínio desconhecido'}{score_label}"
            f"{identity_label}{flow_label}{page_label}"
        )
    if args.research_candidates:
        print("\nPesquisa automática de perfil:")
        if not researched:
            print("  Nenhum candidato elegível encontrado para aprofundamento.")
        for competitor_id, profile_summary, error in researched:
            if error:
                print(f"  Concorrente #{competitor_id}: interrompido — {_safe(error, 300)}")
            else:
                print(
                    f"  Concorrente #{competitor_id}: {profile_summary['queries_completed']} consultas, "
                    f"{profile_summary['results']} resultados, {len(profile_summary['fact_ids'])} fatos candidatos."
                )
    print("\nOs registros são sugestões. Revise evidências e identidade antes de confirmar qualquer concorrente.")
    print("Consulte: python -m intel competitors list " + str(args.investigation_id))
    print("Para revisar uma evidência: python -m intel evidence show ID")
    return 0


def cmd_research(args) -> int:
    if args.yes and not args.execute:
        print("--yes só pode ser usado junto com --execute.", file=sys.stderr)
        return 1
    if not 1 <= args.max_results <= 20:
        print("--max-results precisa estar entre 1 e 20.", file=sys.stderr)
        return 1
    with contextlib.closing(abrir_banco()) as conn:
        try:
            queries = market_discovery.build_profile_queries(
                conn, args.investigation_id, args.competitor_id, max_queries=args.max_queries,
            )
            profile = store.get_competitor(conn, args.investigation_id, args.competitor_id)
        except (market_discovery.MarketDiscoveryError, store.CompetitorError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        _print_research_plan(
            f"Pesquisa automatizada do concorrente candidato #{args.competitor_id} — {_safe(profile['relation']['name'])}",
            queries, max_results=args.max_results,
        )
        if not args.execute:
            print("\nPrévia apenas. Para executar, acrescente --execute (e autorize Tavily previamente).")
            return 0
        not_ready = _check_tavily_ready(conn)
        if not_ready:
            print(not_ready, file=sys.stderr)
            return 1
        if not _confirm_external_execution(yes=args.yes):
            return 1
        try:
            summary = market_discovery.execute_competitor_research(
                conn, args.investigation_id, args.competitor_id,
                max_queries=args.max_queries, max_results=args.max_results,
            )
        except market_discovery.MarketDiscoveryError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print("\nPesquisa de perfil concluída")
    print(f"Consultas concluídas: {summary['queries_completed']} | resultados: {summary['results']}")
    print(f"Search runs: {', '.join('#'+str(item) for item in summary['search_run_ids']) or 'nenhum'}")
    print(f"Evidências: {len(summary['evidence_ids'])} | fatos candidatos: {len(summary['fact_ids'])}")
    print("Fatos extraídos de snippets continuam candidate; confira a página original antes de marcar verified.")
    print(f"Consulte: python -m intel competitors show {args.investigation_id} {args.competitor_id}")
    return 0


def cmd_reprocess(args) -> int:
    """Reinterpreta localmente resultados Tavily já armazenados, sem consumir cota."""
    with contextlib.closing(abrir_banco()) as conn:
        try:
            summary = market_discovery.reprocess_saved_discovery(
                conn, args.investigation_id, args.opportunity_id,
            )
        except market_discovery.MarketDiscoveryError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        candidates_by_id = {
            row["competitor_id"]: row
            for row in store.list_competitors(conn, args.investigation_id)
        }
    print("Reinterpretação local de resultados Tavily salvos — nenhuma chamada externa realizada")
    print(f"Consultas históricas encontradas: {summary['runs_processed']}")
    print(f"Documentos históricos examinados: {summary['documents_processed']}")
    print(f"Páginas interpretadas/atualizadas: {summary['pages_recorded']}")
    print(f"Resultados filtrados pela regra atual: {summary['filtered']}")
    print(f"Documentos sem evidência Tavily rastreável: {summary['missing_evidence']}")
    print(f"Empresas candidatas relevantes: {len(summary['candidates'])}")
    for item in summary["candidates"]:
        row = candidates_by_id.get(item["competitor_id"])
        # sqlite3.Row permite acesso por chave, mas não implementa dict.get().
        candidate_name = row["name"] if row is not None and row["name"] else item["name"]
        print(
            f"  #{item['competitor_id']} {_safe(candidate_name, 100)} "
            f"| domínio={item['domain']} | identidade sugerida={_safe(item['identity_candidate'], 100)} "
            f"| fluxo={item['business_flow']} | página={item['page_type']}"
        )
    print("Nenhuma empresa/evidência foi confirmada ou apagada; revise cada fonte original.")
    print(f"Consulte: python -m intel competitors list {args.investigation_id}")
    return 0


def register(sub) -> None:
    root = sub.add_parser("competitors", aliases=["competitor"], help="inteligência competitiva rastreável")
    actions = root.add_subparsers(dest="acao", metavar="ação", required=True)

    discover = actions.add_parser(
        "discover", help="descobre automaticamente concorrentes a partir de uma oportunidade (Tavily)"
    )
    discover.add_argument("investigation_id", type=int)
    discover.add_argument("opportunity_id", type=int)
    discover.add_argument("--max-queries", type=int, default=5, help="1 a 8 consultas (padrão 5)")
    discover.add_argument("--max-results", type=int, default=8, help="1 a 20 resultados por consulta (padrão 8)")
    discover.add_argument(
        "--research-candidates", type=int, default=2,
        help="pesquisa automaticamente o perfil dos 0 a 5 primeiros candidatos (padrão 2; 0 desativa)",
    )
    discover.add_argument("--execute", action="store_true", help="executa as consultas externas após confirmação")
    discover.add_argument("--yes", action="store_true", help="pula a confirmação interativa; exige --execute")
    discover.set_defaults(func=cmd_discover)

    research = actions.add_parser(
        "research", help="investiga site, funcionalidades, integrações, preços e público de um concorrente"
    )
    research.add_argument("investigation_id", type=int)
    research.add_argument("competitor_id", type=int)
    research.add_argument("--max-queries", type=int, default=5, help="1 a 8 consultas (padrão 5)")
    research.add_argument("--max-results", type=int, default=6, help="1 a 20 resultados por consulta (padrão 6)")
    research.add_argument("--execute", action="store_true", help="executa as consultas externas após confirmação")
    research.add_argument("--yes", action="store_true", help="pula a confirmação interativa; exige --execute")
    research.set_defaults(func=cmd_research)

    reprocess = actions.add_parser(
        "reprocess", help="reinterpreta resultados Tavily já salvos sem rede ou consumo de créditos"
    )
    reprocess.add_argument("investigation_id", type=int)
    reprocess.add_argument("opportunity_id", type=int)
    reprocess.set_defaults(func=cmd_reprocess)

    add = actions.add_parser("add", help="cadastra uma empresa como concorrente candidato")
    add.add_argument("investigation_id", type=int)
    add.add_argument("name")
    add.add_argument("--domain", help="domínio oficial/URL pública")
    add.add_argument("--classification", choices=sorted(store.CLASSIFICATIONS), default="direct")
    add.add_argument("--confidence", type=float, default=0.35)
    add.add_argument("--rationale", default="")
    add.set_defaults(func=cmd_add)

    listing = actions.add_parser("list", help="lista empresas associadas à investigação")
    listing.add_argument("investigation_id", type=int)
    listing.add_argument("--include-rejected", action="store_true")
    listing.set_defaults(func=cmd_list)

    show = actions.add_parser("show", help="exibe identidade, evidências e fatos da empresa")
    show.add_argument("investigation_id", type=int)
    show.add_argument("competitor_id", type=int)
    show.set_defaults(func=cmd_show)

    mentions = actions.add_parser("mentions", help="localiza menções dos aliases em documentos já coletados")
    mentions.add_argument("investigation_id", type=int)
    mentions.add_argument("competitor_id", type=int)
    mentions.add_argument("--limit", type=int, default=50)
    mentions.set_defaults(func=cmd_mentions)

    evidence = actions.add_parser("evidence", help="associa evidências à classificação")
    evidence_actions = evidence.add_subparsers(dest="evidence_action", required=True)
    evidence_add = evidence_actions.add_parser("add", help="associa evidência de suporte/contradição/contexto")
    evidence_add.add_argument("investigation_id", type=int)
    evidence_add.add_argument("competitor_id", type=int)
    evidence_add.add_argument("evidence_id", type=int)
    evidence_add.add_argument("--relation", choices=sorted(store.EVIDENCE_RELATIONS), default="supports")
    evidence_add.add_argument("--rationale", default="")
    evidence_add.set_defaults(func=cmd_add_evidence)

    review = actions.add_parser("review", help="revisa a classificação do concorrente")
    review.add_argument("investigation_id", type=int)
    review.add_argument("competitor_id", type=int)
    review.add_argument("--status", choices=sorted(store.RELATION_STATUSES), required=True)
    review.set_defaults(func=cmd_review)

    fact = actions.add_parser("fact", help="registra e revisa fatos comparativos")
    fact_actions = fact.add_subparsers(dest="fact_action", required=True)
    fact_add = fact_actions.add_parser("add", help="registra fato candidato ligado a evidências")
    fact_add.add_argument("investigation_id", type=int)
    fact_add.add_argument("competitor_id", type=int)
    fact_add.add_argument("--attribute", choices=sorted(store.FACT_ATTRIBUTES), required=True)
    fact_add.add_argument("--value", required=True)
    fact_add.add_argument("--evidence", type=int, action="append", required=True,
                          help="ID de evidência; repita a opção para adicionar mais de uma")
    fact_add.add_argument("--amount", type=float)
    fact_add.add_argument("--currency", help="moeda de três letras, ex.: BRL ou USD")
    fact_add.add_argument("--period", help="período, ex.: monthly, annual, per_user_month")
    fact_add.add_argument("--confidence", type=float, default=0.5)
    fact_add.add_argument("--notes", default="")
    fact_add.set_defaults(func=cmd_fact_add)

    fact_evidence = fact_actions.add_parser("evidence", help="associa evidência adicional/contraditória a um fato")
    fact_evidence_actions = fact_evidence.add_subparsers(dest="fact_evidence_action", required=True)
    fact_evidence_add = fact_evidence_actions.add_parser("add")
    fact_evidence_add.add_argument("investigation_id", type=int)
    fact_evidence_add.add_argument("fact_id", type=int)
    fact_evidence_add.add_argument("evidence_id", type=int)
    fact_evidence_add.add_argument("--relation", choices=sorted(store.EVIDENCE_RELATIONS), default="supports")
    fact_evidence_add.add_argument("--rationale", default="")
    fact_evidence_add.set_defaults(func=cmd_fact_evidence)

    fact_review = fact_actions.add_parser("review", help="marca um fato candidate, needs_review, verified ou rejected")
    fact_review.add_argument("investigation_id", type=int)
    fact_review.add_argument("fact_id", type=int)
    fact_review.add_argument("--status", choices=sorted(store.FACT_STATUSES), required=True)
    fact_review.set_defaults(func=cmd_fact_review)

    matrix = actions.add_parser("compare", help="gera matriz com lacunas explícitas")
    matrix.add_argument("investigation_id", type=int)
    matrix.add_argument("--format", choices=("table", "json"), default="table")
    matrix.set_defaults(func=cmd_compare)

"""Comandos: search hn | runs | show."""

import contextlib
import json
import dataclasses
import sys

from intel import governance, hn_search, investigations, search_store
from intel.governance import GovernanceError
from intel.safehttp import HttpError, HttpStatusError
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _linha(texto, limite=240) -> str:
    texto = " ".join(sanitize_terminal(texto or "").split())
    return texto if len(texto) <= limite else texto[: limite - 1] + "…"


def _imprimir_hit(indice: int, hit: dict) -> None:
    meta = [_linha(hit["kind"], 40)]
    if hit["score"] is not None:
        meta.append(f"{hit['score']} pts")
    if hit["published_at"]:
        meta.append(hit["published_at"][:10])
    if hit["author"]:
        meta.append(_linha(hit["author"], 80))
    print(f"[{indice}] " + " · ".join(meta))
    if hit["title"]:
        print(f"    {_linha(hit['title'], 120)}")
    if hit["text"]:
        print(f"    {_linha(hit['text'])}")
    destino = f"  ->  {_linha(hit['target_url'], 500)}" if hit["target_url"] else ""
    print(f"    {_linha(hit['url'], 500)}{destino}")


def cmd_hn(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        investigacao_id = None
        if args.investigation:
            inv = investigations.obter(conn, args.investigation)
            if inv is None:
                print(f"Investigação não encontrada: {args.investigation}", file=sys.stderr)
                return 1
            investigacao_id = inv["id"]
        since = args.since if args.since is not None else (inv["since_date"] if args.investigation else None)
        until = args.until if args.until is not None else (inv["until_date"] if args.investigation else None)
        date_mode = args.date_mode or (inv["date_mode"] if args.investigation else "strict")
        # Exiba o dado exato que será transmitido antes de abrir a conexão externa.
        print(f"Consulta que será enviada a {hn_search.HOST} (se autorizada e dentro da cota): "
              f"{_linha(args.consulta, hn_search.QUERY_MAX)}")
        if since or until:
            print(f"Período: {since or 'sem início'} até {until or 'sem fim'} | modo: {date_mode}")
        try:
            resultado = hn_search.search(
                conn, args.consulta, tags=args.tags, limit=args.limit, page=args.page,
                investigation_id=investigacao_id, since=since, until=until,
                date_mode=date_mode)
        except hn_search.SearchError as exc:
            print(exc, file=sys.stderr)
            return 1
        except GovernanceError as exc:
            print(exc, file=sys.stderr)
            return 1
        except HttpStatusError as exc:
            if exc.status in (403, 429):
                print(f"O provedor recusou ou limitou a requisição (HTTP {exc.status}). "
                      "Interrompi: tente de novo mais tarde (a cota local já contou esta chamada).",
                      file=sys.stderr)
            else:
                print(f"Falha na busca: {exc}", file=sys.stderr)
            return 1
        except HttpError as exc:
            print(f"Falha na busca: {exc}", file=sys.stderr)
            return 1
        run_id = None if args.no_save else search_store.save_run(conn, resultado, investigacao_id)
        stored_metrics = {}
        stored_quality = {}
        if run_id:
            saved_run, _ = search_store.get_run(conn, run_id)
            try:
                stored_params = json.loads(saved_run["params"] or "{}")
                stored_metrics = stored_params.get("metrics", {})
                stored_quality = stored_params.get("result_quality", {})
            except (TypeError, ValueError):
                stored_metrics, stored_quality = {}, {}
        uso = governance.usage_summary(conn, hn_search.PROVIDER)[0]

    for i, hit in enumerate(resultado.hits, 1):
        _imprimir_hit(i, dataclasses.asdict(hit))
    if not resultado.hits:
        print("Nenhum resultado.")
    print(f"\n{len(resultado.hits)} resultados únicos recebidos de {resultado.total} informados pelo Hacker News.")
    diag = resultado.diagnostics or {}
    print(
        "Diagnóstico: recebidos={raw_items_received} | válidos={valid_items} | "
        "inválidos={invalid_items} | duplicados na página={duplicates_in_page} | "
        "descartados por data={temporal_drops}".format(**{
            key: diag.get(key, 0) for key in (
                "raw_items_received", "valid_items", "invalid_items",
                "duplicates_in_page", "temporal_drops",
            )
        })
    )
    if not resultado.hits and resultado.total == 0:
        print("Interpretação: zero nesta consulta/fonte; não significa que o problema inexista.")
    if run_id:
        metrics = stored_metrics
        if metrics:
            print(
                "Persistência: novos={new_documents} | já conhecidos={already_known_documents} | "
                "ocupação da página={page_fill_rate_pct}% | taxa de documentos novos={new_document_rate_pct}%".format(**{
                    key: metrics.get(key, 0) for key in (
                        "new_documents", "already_known_documents", "page_fill_rate_pct",
                        "new_document_rate_pct",
                    )
                })
            )
        if stored_quality:
            warnings = ",".join(stored_quality.get("warnings", [])) or "nenhum sinal forte detectado"
            print(
                f"Triagem heurística: {stored_quality.get('status', 'unknown')} | "
                f"bots={stored_quality.get('automated_author_count', 0)} | "
                f"títulos repetidos={stored_quality.get('repeated_title_items', 0)} | "
                f"baixa sobreposição={stored_quality.get('low_query_overlap_count', 0)} | "
                f"sinais={_linha(warnings, 240)}"
            )
    print(f"Salvo como busca #{run_id}." if run_id else "Não salvo (--no-save).")
    print(f"Cota local ({hn_search.PROVIDER}, {uso['unit']}/hora): {uso['used']} de {uso['maximum']}.")
    return 0


def cmd_runs(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        linhas = search_store.list_runs(conn, args.limit)
    if not linhas:
        print("Nenhuma busca salva ainda.")
        return 0
    for r in linhas:
        print(f"#{r['id']}  {r['ran_at']}  {r['provider']}  \"{_linha(r['query'], 60)}\"  "
              f"({r['saved']} salvos de {r['total_hits']})")
    return 0


def cmd_show(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        run, hits = search_store.get_run(conn, args.run_id)
    if run is None:
        print(f"Busca não encontrada: #{args.run_id}", file=sys.stderr)
        return 1
    print(f"Busca #{run['id']} em {run['ran_at']} ({run['provider']}): \"{_linha(run['query'], 200)}\"")
    try:
        stored = json.loads(run["params"] or "{}")
        metrics = stored.get("metrics", {})
        result_quality = stored.get("result_quality", {})
    except (TypeError, ValueError):
        metrics, result_quality = {}, {}
    if metrics:
        print(
            "Métricas: API={api_total_hits} | únicos na página={unique_documents_in_page} | "
            "novos={new_documents} | já conhecidos={already_known_documents} | "
            "duplicados={duplicates_in_page} | descartados por data={temporal_drops}".format(**{
                key: metrics.get(key, 0) for key in (
                    "api_total_hits", "unique_documents_in_page", "new_documents",
                    "already_known_documents", "duplicates_in_page", "temporal_drops",
                )
            })
        )
    if result_quality:
        warnings = ", ".join(result_quality.get("warnings", [])) or "nenhum sinal forte detectado"
        print(
            f"Triagem heurística: {result_quality.get('status', 'unknown')} | "
            f"autores automatizados={result_quality.get('automated_author_count', 0)} | "
            f"títulos repetidos={result_quality.get('repeated_title_items', 0)} | "
            f"baixa sobreposição lexical={result_quality.get('low_query_overlap_count', 0)}"
        )
        print(f"  Sinais: {_linha(warnings, 300)}")
        print(f"  { _linha(result_quality.get('interpretation', ''), 300) }")
    elif metrics:
        print("Triagem heurística: indisponível para esta busca legada.")
    for i, hit in enumerate(hits, 1):
        _imprimir_hit(i, dict(hit))
    return 0


def register(sub) -> None:
    busca = sub.add_parser("search", help="buscas em provedores autorizados")
    acoes = busca.add_subparsers(dest="acao", metavar="ação", required=True)
    hn = acoes.add_parser("hn", help="busca no Hacker News (provedor hn_algolia)")
    hn.add_argument("consulta")
    hn.add_argument("--tags", choices=sorted(hn_search.TAGS), default="both",
                    help="story, comment ou both (padrão)")
    hn.add_argument("--limit", type=int, default=20,
                    help=f"resultados por página (1 a {hn_search.LIMIT_MAX}; padrão 20)")
    hn.add_argument("--page", type=int, default=0,
                    help="página do resultado (começa em zero; cada página consome uma requisição)")
    hn.add_argument("--investigation", metavar="id|nome",
                    help="associa a busca a uma investigação e herda seu período")
    hn.add_argument("--since", help="data inicial inclusiva (YYYY-MM-DD); substitui a da investigação")
    hn.add_argument("--until", help="data final inclusiva (YYYY-MM-DD); substitui a da investigação")
    hn.add_argument("--date-mode", choices=("strict", "priority"),
                    help="strict exclui datas desconhecidas/fora do período; priority preserva contexto histórico")
    hn.add_argument("--no-save", action="store_true", help="mostra sem gravar no banco")
    hn.set_defaults(func=cmd_hn)
    runs = acoes.add_parser("runs", help="lista as buscas salvas")
    runs.add_argument("--limit", type=int, default=20)
    runs.set_defaults(func=cmd_runs)
    show = acoes.add_parser("show", help="mostra os resultados de uma busca salva")
    show.add_argument("run_id", type=int)
    show.set_defaults(func=cmd_show)

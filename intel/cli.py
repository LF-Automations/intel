"""Interface de linha de comando (argparse, biblioteca padrão)."""

import argparse
import contextlib
import sqlite3
import sys

from intel import __version__
from intel import cli_plan
from intel import cli_orchestrator
from intel import cli_analyzer
from intel import cli_provider
from intel import cli_search
from intel import cli_competitors
from intel import cli_document
from intel import cli_problems
from intel import cli_opportunities
from intel import investigations
from intel.db import connect, default_db_path, schema_version
from intel.investigations import InvestigationError
from intel.migrations import migrate
from intel.session import abrir_banco as _abrir_banco


# --- db ---------------------------------------------------------------------

def cmd_db_init(args) -> int:
    """Cria o banco (se não existir) e aplica as migrações pendentes."""
    caminho = default_db_path()
    conn = connect()
    try:
        versao = migrate(conn)
    finally:
        conn.close()
    print(f"Banco: {caminho}")
    print(f"Schema na versão {versao}")
    return 0


def cmd_db_info(args) -> int:
    """Mostra caminho, tamanho, versões e tabelas do banco."""
    caminho = default_db_path()
    if not caminho.exists():
        print(f"O banco ainda não existe em {caminho}", file=sys.stderr)
        print("Crie-o com: python -m intel db init", file=sys.stderr)
        return 1
    conn = connect()
    try:
        versao = schema_version(conn)
        modo = conn.execute("PRAGMA journal_mode").fetchone()[0]
        tabelas = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
    finally:
        conn.close()
    print(f"Banco: {caminho} ({caminho.stat().st_size / 1024:.0f} KiB)")
    print(f"Schema: versão {versao} | journal_mode: {modo}")
    print("Tabelas: " + (", ".join(tabelas) if tabelas else "(nenhuma)"))
    return 0


# --- investigation ----------------------------------------------------------

def cmd_inv_add(args) -> int:
    with contextlib.closing(_abrir_banco()) as conn:
        try:
            novo_id = investigations.criar(
                conn, args.nome, args.descricao, since=args.since,
                until=args.until, date_mode=args.date_mode)
        except InvestigationError as exc:
            print(exc, file=sys.stderr)
            return 1
    print(f"Investigação criada: #{novo_id} {args.nome.strip()}")
    return 0


def cmd_inv_list(args) -> int:
    with contextlib.closing(_abrir_banco()) as conn:
        linhas = investigations.listar(conn)
    if not linhas:
        print("Nenhuma investigação ainda.")
        print('Crie uma com: python -m intel investigation add "nome"')
        return 0
    print(f"{'ID':>3}  {'STATUS':<8}  {'CRIADA (UTC)':<16}  NOME")
    for linha in linhas:
        criada = linha["created_at"][:16].replace("T", " ")
        print(f"{linha['id']:>3}  {linha['status']:<8}  {criada:<16}  {linha['name']}")
    return 0


def cmd_inv_show(args) -> int:
    with contextlib.closing(_abrir_banco()) as conn:
        inv = investigations.obter(conn, args.ref)
    if inv is None:
        print(f"Investigação não encontrada: {args.ref}", file=sys.stderr)
        return 1
    print(f"#{inv['id']} {inv['name']}")
    print(f"Status: {inv['status']}")
    print(f"Criada em: {inv['created_at']}")
    print(f"Atualizada em: {inv['updated_at']}")
    print("Descrição: " + (inv["description"] or "(sem descrição)"))
    print(f"Período: {inv['since_date'] or 'sem início'} até {inv['until_date'] or 'sem fim'}")
    print(f"Modo temporal: {inv['date_mode']}")
    return 0


def cmd_inv_period(args) -> int:
    with contextlib.closing(_abrir_banco()) as conn:
        try:
            investigations.definir_periodo(
                conn, args.ref, since=args.since, until=args.until, mode=args.mode)
        except InvestigationError as exc:
            print(exc, file=sys.stderr)
            return 1
    print(f"Período da investigação '{args.ref}' atualizado.")
    return 0


# --- parser -----------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="intel",
        description="Plataforma pessoal de inteligência de mercado (local-first).",
    )
    parser.add_argument(
        "--version", action="version", version=f"intel {__version__}"
    )
    sub = parser.add_subparsers(dest="comando", metavar="comando")

    db = sub.add_parser("db", help="gerenciar o banco de dados")
    db_sub = db.add_subparsers(dest="acao", metavar="ação", required=True)
    db_sub.add_parser(
        "init", help="cria o banco e aplica as migrações"
    ).set_defaults(func=cmd_db_init)
    db_sub.add_parser(
        "info", help="mostra caminho, versão do schema e tabelas"
    ).set_defaults(func=cmd_db_info)

    inv = sub.add_parser(
        "investigation", aliases=["inv"],
        help="cadastrar e consultar investigações",
    )
    inv_sub = inv.add_subparsers(dest="acao", metavar="ação", required=True)
    add = inv_sub.add_parser("add", help="cria uma investigação")
    add.add_argument("nome")
    add.add_argument("-d", "--descricao", default="",
                     help="descrição curta (objetivo, escopo)")
    add.add_argument("--since", help="data inicial inclusiva (YYYY-MM-DD)")
    add.add_argument("--until", help="data final inclusiva (YYYY-MM-DD)")
    add.add_argument("--date-mode", choices=("strict", "priority"), default="strict",
                     help="strict exclui datas desconhecidas; priority preserva histórico")
    add.set_defaults(func=cmd_inv_add)
    inv_sub.add_parser(
        "list", help="lista as investigações"
    ).set_defaults(func=cmd_inv_list)
    show = inv_sub.add_parser("show", help="mostra uma investigação")
    show.add_argument("ref", metavar="id|nome")
    show.set_defaults(func=cmd_inv_show)
    period = inv_sub.add_parser("period", help="define o período temporal de uma investigação")
    period.add_argument("ref", metavar="id|nome")
    period.add_argument("--since", help="data inicial inclusiva (YYYY-MM-DD)")
    period.add_argument("--until", help="data final inclusiva (YYYY-MM-DD)")
    period.add_argument("--mode", choices=("strict", "priority"), default="strict")
    period.set_defaults(func=cmd_inv_period)

    cli_plan.register(sub)
    cli_orchestrator.register(sub)
    cli_analyzer.register(sub)
    cli_provider.register(sub)
    cli_search.register(sub)
    cli_competitors.register(sub)
    cli_document.register(sub)
    cli_problems.register(sub)
    cli_opportunities.register(sub)
    return parser


def main(argv=None) -> int:
    """Ponto de entrada da CLI. Retorna o código de saída do processo."""
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 0
    try:
        return func(args)
    except sqlite3.OperationalError as exc:
        detail = str(exc)
        lowered = detail.lower()
        if "locked" in lowered or "busy" in lowered:
            print(
                "Banco SQLite ocupado ou bloqueado. A operação foi interrompida; "
                "verifique se outro processo está utilizando o banco antes de retomar.",
                file=sys.stderr,
            )
        else:
            print(f"Erro operacional do SQLite: {detail}", file=sys.stderr)
        return 1

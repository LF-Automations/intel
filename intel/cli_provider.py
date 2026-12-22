"""Comandos: provider list | enable | disable."""

import contextlib
import os
import sys

from intel import governance
from intel.providers import REGISTRY, UnknownProvider, get_spec
from intel.session import abrir_banco

_JANELA = {"hour": "hora", "day": "dia", "month": "30 dias"}


def _chave(spec) -> str:
    if not spec.key_env:
        return "não exige"
    if os.environ.get(spec.key_env, "").strip():
        return f"definida em {spec.key_env}"
    return f"AUSENTE (defina {spec.key_env} no ambiente)"


def cmd_list(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        for nome in sorted(REGISTRY):
            spec = REGISTRY[nome]
            estado = "AUTORIZADO" if governance.is_enabled(conn, nome) else "não autorizado"
            print(f"{nome}  [{estado}]  {spec.label}")
            print(f"  chave: {_chave(spec)}")
            partes = [
                f"{u['unit']}/{_JANELA[u['window']]}: {u['used']} de {u['maximum']}"
                for u in governance.usage_summary(conn, nome)
            ]
            print("  cota local: " + " | ".join(partes))
            pausa = governance.cooldown_remaining(conn, nome)
            if pausa:
                print(f"  backoff ativo: aproximadamente {pausa} segundo(s)")
    return 0


def cmd_enable(args) -> int:
    try:
        spec = get_spec(args.nome)
    except UnknownProvider as exc:
        print(exc, file=sys.stderr)
        return 1
    with contextlib.closing(abrir_banco()) as conn:
        if governance.is_enabled(conn, spec.name):
            print(f"'{spec.name}' já está autorizado.")
            return 0
        if not args.yes:
            print(f"Provedor: {spec.label}")
            print(f"O que sai do seu computador: {spec.data_sent}")
            print(f"Condições verificadas em {spec.verified_on}: {spec.terms_url}")
            if spec.notes:
                print(f"Observações: {spec.notes}")
            print("A operação autorizada poderá enviar ao provedor os dados descritos acima.")
            print("Não inclua senhas, dados pessoais, informações de clientes ou ideias confidenciais.")
            print("Arquivos locais não são anexados automaticamente.")
            try:
                resposta = input(f"Para autorizar, digite o nome do provedor ({spec.name}): ")
            except EOFError:
                resposta = ""
            if resposta.strip() != spec.name:
                print("Não autorizado.", file=sys.stderr)
                return 1
        governance.set_enabled(conn, spec.name, True)
    print(f"'{spec.name}' autorizado.")
    if spec.key_env and not os.environ.get(spec.key_env, "").strip():
        print(f"Atenção: defina {spec.key_env} no ambiente antes de usar (a chave nunca é gravada no banco).")
    return 0


def cmd_disable(args) -> int:
    try:
        spec = get_spec(args.nome)
    except UnknownProvider as exc:
        print(exc, file=sys.stderr)
        return 1
    with contextlib.closing(abrir_banco()) as conn:
        governance.set_enabled(conn, spec.name, False)
    print(f"'{spec.name}' desautorizado.")
    return 0


def register(sub) -> None:
    prov = sub.add_parser(
        "provider", help="provedores externos: autorizar, desautorizar e ver cotas"
    )
    acoes = prov.add_subparsers(dest="acao", metavar="ação", required=True)
    acoes.add_parser(
        "list", help="mostra provedores, autorização e cota local"
    ).set_defaults(func=cmd_list)
    en = acoes.add_parser("enable", help="autoriza um provedor (pede confirmação)")
    en.add_argument("nome")
    en.add_argument("--yes", action="store_true", help="confirma sem perguntar")
    en.set_defaults(func=cmd_enable)
    dis = acoes.add_parser("disable", help="retira a autorização de um provedor")
    dis.add_argument("nome")
    dis.set_defaults(func=cmd_disable)

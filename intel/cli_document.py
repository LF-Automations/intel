"""Comandos para importar documentos de texto sem acesso à rede."""

import contextlib
import sys

from intel.manual_import import ManualImportError, import_text_document
from intel.session import abrir_banco
from intel.textutil import sanitize_terminal


def _safe(value, limit=240):
    text = " ".join(sanitize_terminal(str(value or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cmd_add(args) -> int:
    with contextlib.closing(abrir_banco()) as conn:
        try:
            result = import_text_document(
                conn, investigation_id=args.investigation_id,
                title=args.title, url=args.url, text_file=args.text_file,
                published_at=args.published_at,
            )
        except ManualImportError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    document = result["document"]
    print(f"Documento importado: #{document['id']} — {_safe(document['title'])}")
    print(f"Investigação: #{args.investigation_id} | busca local: #{result['run_id']}")
    print(f"Fonte: {_safe(document['source_name'] or 'desconhecida')} | {_safe(document['url'], 400)}")
    print(f"Conteúdo: {result['content_bytes']} bytes | SHA-256: {document['content_hash']}")
    print("Importação local: nenhuma requisição externa, provedor ou cota foi utilizada.")
    print(f"Próximo passo: python -m intel analyze {args.investigation_id}")
    return 0


def register(sub) -> None:
    root = sub.add_parser("document", help="importar documentos públicos em texto, sem rede")
    actions = root.add_subparsers(dest="acao", metavar="ação", required=True)
    add = actions.add_parser("add", help="importa arquivo UTF-8 com texto copiado de uma fonte pública")
    add.add_argument("investigation_id", type=int)
    add.add_argument("--title", required=True)
    add.add_argument("--url", required=True)
    add.add_argument("--text-file", required=True, help="arquivo de texto UTF-8 (máximo 256 KiB)")
    add.add_argument("--published-at", help="data publicada na fonte (YYYY-MM-DD ou ISO 8601)")
    add.set_defaults(func=cmd_add)

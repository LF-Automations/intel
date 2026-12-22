#!/usr/bin/env python3
"""Exporta contexto de desenvolvimento versionado; não faz rede nem usa o banco."""
import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


class ExportError(RuntimeError):
    pass


ROOT_FILES = {"AGENTS.md", "CONTRIBUTING.md", "CHANGELOG.md", "README.md", ".gitignore"}
SOURCE_DIRS = {"intel", "tests", "scripts", "docs"}
EXTENSIONS = {".py", ".md", ".json"}
MAX_SOURCE = 2 * 1024 * 1024
MAX_OUTPUT = 512 * 1024


def git(repo, *args):
    result = subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(repo), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise ExportError(f"git {args[0]}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def check_path(name):
    path = PurePosixPath(name)
    if (not name or name != path.as_posix() or path.is_absolute()
            or ".." in path.parts or "\\" in name
            or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise ExportError(f"caminho inválido: {name!r}")
    if name in ROOT_FILES:
        return
    if (len(path.parts) < 2 or path.parts[0] not in SOURCE_DIRS
            or path.suffix not in EXTENSIONS
            or any(p.startswith(".") for p in path.parts)):
        raise ExportError(f"arquivo fora do escopo textual permitido: {name}")


def read_blob(repo, head, name):
    check_path(name)
    entries = git(repo, "ls-tree", "-z", head, "--", name).split(b"\0")
    entries = [entry for entry in entries if entry]
    if len(entries) != 1:
        raise ExportError(f"arquivo não encontrado no commit: {name}")
    metadata, raw_name = entries[0].split(b"\t", 1)
    mode, kind, oid = metadata.decode("ascii").split()
    if os.fsdecode(raw_name) != name or kind != "blob" or mode not in {"100644", "100755"}:
        raise ExportError(f"não é arquivo regular versionado: {name}")
    if int(git(repo, "cat-file", "-s", oid)) > MAX_SOURCE:
        raise ExportError(f"arquivo excede limite de leitura de 2 MiB: {name}")
    data = git(repo, "cat-file", "blob", oid)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ExportError(f"arquivo não é UTF-8: {name}") from exc
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text) or "\x7f" in text:
        raise ExportError(f"arquivo contém caracteres de controle: {name}")
    return text, hashlib.sha256(data).hexdigest()


def parse_slice(value):
    match = re.fullmatch(r"(.+):([1-9][0-9]*):([1-9][0-9]*)", value)
    if not match:
        raise argparse.ArgumentTypeError("use CAMINHO:INICIO:FIM (linhas inclusivas)")
    name, start, end = match.groups()
    try:
        start, end = int(start), int(end)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("intervalo inválido") from exc
    if start > end:
        raise argparse.ArgumentTypeError("INICIO deve ser menor ou igual a FIM")
    return name, start, end


def export(args):
    repo = Path(os.fsdecode(git(args.repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
    if git(repo, "status", "--porcelain", "--untracked-files=all"):
        raise ExportError("árvore Git não está limpa; exporte um checkpoint confirmado")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    branch = git(repo, "branch", "--show-current").decode().strip() or "(detached)"
    if args.output.suffix != ".txt":
        raise ExportError("a saída deve ser um arquivo .txt")
    output = args.output.expanduser().absolute()
    if output.resolve().is_relative_to(repo) or output.parent.resolve().is_relative_to(repo):
        raise ExportError("saída deve ficar fora do repositório")
    if not output.parent.is_dir():
        raise ExportError("diretório de saída não existe")
    task = args.task.strip()
    if not task or len(task) > 4000:
        raise ExportError("tarefa deve ter entre 1 e 4000 caracteres")
    if any(ord(c) < 32 and c not in "\t\n" for c in task) or "\x7f" in task:
        raise ExportError("tarefa contém caracteres de controle")
    selections = [("AGENTS.md", None, None)]
    selections += [(name, None, None) for name in args.file if name != "AGENTS.md"]
    selections += args.slice
    if len(selections) == 1:
        raise ExportError("selecione ao menos um arquivo ou recorte além de AGENTS.md")
    if len(selections) > 40:
        raise ExportError("máximo de 40 seções, incluindo AGENTS.md")
    if len(set(selections)) != len(selections):
        raise ExportError("seleção duplicada")
    full = {name for name, start, _ in selections if start is None}
    if any(name in full for name, start, _ in selections if start is not None):
        raise ExportError("não combine arquivo integral e recortes do mesmo arquivo")
    packet = bytearray()

    def add(text):
        data = text.encode("utf-8")
        if len(packet) + len(data) > args.max_bytes:
            raise ExportError("pacote excede --max-bytes; reduza arquivos ou intervalos (sem truncamento)")
        packet.extend(data)

    add(f"INTEL — CONTEXTO DE DESENVOLVIMENTO\nCommit: {head}\nBranch: {branch}\n"
        "Árvore Git: limpa na exportação\nOrigem: arquivos regulares do commit indicado\n"
        "Revise o conteúdo antes de compartilhar; não há detector de segredos.\n"
        f"\n=== TAREFA ===\n{task}\n")
    for name, start, end in selections:
        text, digest = read_blob(repo, head, name)
        # Git/Python usam LF como separador; não trate caracteres Unicode como novas linhas.
        lines = text.split("\n") if text else []
        if lines and lines[-1] == "":
            lines.pop()
        if start is None:
            start, end = 1, len(lines)
        elif end > len(lines):
            raise ExportError(f"intervalo fora do arquivo {name}: {start}:{end}, total {len(lines)}")
        add(f"\n=== ARQUIVO: {name} ===\nSHA-256 do blob: {digest}\n"
            f"Linhas: {start}-{end} de {len(lines)}\n")
        for index in range(start, end + 1):
            add(f"{index:6d} | {lines[index - 1]}\n")
    if git(repo, "rev-parse", "HEAD").decode().strip() != head or git(repo, "status", "--porcelain", "--untracked-files=all"):
        raise ExportError("estado Git mudou durante a exportação")
    # O_EXCL impede sobrescrita inclusive de symlinks no caminho final.
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(packet)
    print(f"Pacote: {output}\nCommit: {head}\nSeções: {len(selections)}\nBytes: {len(packet)}")
    print("Revise antes de compartilhar; nenhum conteúdo foi enviado à rede.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--task", required=True, help="objetivo e escopo da tarefa (sem segredos)")
    parser.add_argument("--file", action="append", default=[], help="caminho relativo versionado; repetir")
    parser.add_argument("--slice", action="append", type=parse_slice, default=[], help="CAMINHO:INICIO:FIM; repetir")
    parser.add_argument("--output", type=Path, required=True, help="arquivo .txt novo fora do repositório")
    parser.add_argument("--max-bytes", type=int, default=64 * 1024)
    args = parser.parse_args(argv)
    if not 1 <= args.max_bytes <= MAX_OUTPUT:
        parser.error("--max-bytes deve estar entre 1 e 524288")
    try:
        return export(args)
    except (ExportError, OSError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

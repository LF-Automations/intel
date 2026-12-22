#!/usr/bin/env python3
"""Valida patches revisados em worktree descartável; nunca integra alterações."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


class ValidationError(RuntimeError):
    pass


def git(repo, *args):
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise ValidationError(f"git {args[0]}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def clean(repo):
    return not git(repo, "status", "--porcelain", "--untracked-files=all")


def test_env(worktree, directory):
    directory.mkdir(mode=0o700)
    env = {
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.defpath)),
        "HOME": str(directory), "INTEL_DB": str(directory / "intel.db"),
        "XDG_DATA_HOME": str(directory / "data"),
        "XDG_CONFIG_HOME": str(directory / "config"),
        "XDG_CACHE_HOME": str(directory / "cache"),
        "TMPDIR": str(directory / "tmp"), "PYTHONPATH": str(worktree),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
        "LC_ALL": "C.UTF-8",
    }
    (directory / "tmp").mkdir(mode=0o700)
    return env


def run_tests(worktree, run_dir, phase, args, timeout):
    log = run_dir / f"{phase}.log"
    print(f"=== {phase} ===", flush=True)
    with log.open("wb") as stream:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "unittest", *args], cwd=worktree,
                env=test_env(worktree, run_dir / phase), stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValidationError(f"{phase}: tempo limite excedido; veja {log}") from exc
    output = log.read_text(encoding="utf-8", errors="replace")
    counts = re.findall(r"^Ran (\d+) tests? in ", output, re.MULTILINE)
    successes = re.findall(r"^OK(?: \(([^\n]*)\))?$", output, re.MULTILINE)
    if result.returncode or not counts or not successes or int(counts[-1]) == 0:
        raise ValidationError(f"{phase}: testes falharam ou nenhum teste confirmado; veja {log}")
    skipped = re.search(r"\bskipped=(\d+)", successes[-1])
    expected = re.search(r"\bexpected failures=(\d+)", successes[-1])
    summary = {"tests": int(counts[-1]), "skipped": int(skipped[1]) if skipped else 0,
               "expected_failures": int(expected[1]) if expected else 0}
    print(summary, flush=True)
    return summary


def validate(args):
    repo = Path(os.fsdecode(git(args.repo, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
    if not clean(repo):
        raise ValidationError("árvore principal não está limpa")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    branch = git(repo, "branch", "--show-current").decode().strip()
    data = args.patch.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if args.sha256 and args.sha256.lower() != digest:
        raise ValidationError("SHA-256 diferente do esperado")
    output = args.output_dir.expanduser().resolve()
    if output.is_relative_to(repo):
        raise ValidationError("diretório de saída deve ficar fora do repositório")
    output.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="intel-validacao-", dir=output))
    print(f"Relatórios: {run_dir}", flush=True)
    patch = run_dir / "patch-validado.patch"
    patch.write_bytes(data)
    worktree = run_dir / "projeto"
    report = {"status": "failed", "commit": head, "branch": branch, "sha256": digest,
              "allowed": sorted(set(args.allow)), "files": [], "tests": {},
              "network_blocked": False, "worktree_removed": False}
    created = False
    try:
        git(repo, "worktree", "add", "--detach", str(worktree), head)
        created = True
        git(worktree, "apply", "--check", "--index", "--whitespace=error-all", str(patch))
        report["tests"]["baseline"] = run_tests(
            worktree, run_dir, "baseline", ["discover", "-s", "tests"], args.timeout)
        if not clean(worktree):
            raise ValidationError("baseline modificou a worktree")
        git(worktree, "apply", "--index", "--whitespace=error-all", str(patch))
        paths = git(worktree, "diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD")
        files = {os.fsdecode(p) for p in paths.split(b"\0") if p}
        report["files"] = sorted(files)
        if not files or files != set(args.allow):
            raise ValidationError(f"escopo diferente do autorizado: {sorted(files)}")
        git(worktree, "diff", "--check")
        git(worktree, "diff", "--cached", "--check")
        staged = git(worktree, "diff", "--cached", "--binary", "--full-index", "HEAD")
        if args.test:
            report["tests"]["specific"] = run_tests(
                worktree, run_dir, "specific", ["-v", *args.test], args.timeout)
        report["tests"]["full"] = run_tests(
            worktree, run_dir, "full", ["discover", "-s", "tests"], args.timeout)
        base, full = (report["tests"][key] for key in ("baseline", "full"))
        if (full["tests"] < base["tests"] or full["skipped"] > base["skipped"]
                or full["expected_failures"] > base["expected_failures"]):
            raise ValidationError("redução da suíte ou aumento de testes ignorados/falhas esperadas")
        if git(worktree, "diff", "--cached", "--binary", "--full-index", "HEAD") != staged:
            raise ValidationError("testes modificaram alterações staged")
        if git(worktree, "diff", "--name-only") or git(worktree, "ls-files", "--others", "--exclude-standard"):
            raise ValidationError("testes deixaram alterações não previstas")
        git(worktree, "diff", "--cached", "--check")
        if git(repo, "rev-parse", "HEAD").decode().strip() != head or not clean(repo):
            raise ValidationError("estado do projeto principal mudou durante a validação")
        report["status"] = "passed"
    except (ValidationError, OSError) as exc:
        report["error"] = str(exc)
    finally:
        if created:
            try:
                git(repo, "worktree", "remove", "--force", str(worktree))
                report["worktree_removed"] = True
            except (ValidationError, OSError) as exc:
                report["status"] = "failed"
                report["cleanup_error"] = str(exc)
        # Uma interrupção também deixa relatório com status failed.
        (run_dir / "resultado.json").write_text(
            json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    if report["status"] != "passed":
        raise ValidationError(report.get("error") or report.get("cleanup_error") or "validação interrompida")
    print("VALIDAÇÃO APROVADA (não integrada)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("patch", type=Path)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--output-dir", type=Path, default=Path.home() / "Downloads")
    parser.add_argument("--allow", action="append", required=True, help="arquivo autorizado; repetir")
    parser.add_argument("--test", action="append", default=[], help="módulo unittest; repetir")
    parser.add_argument("--sha256", help="hash esperado do patch")
    parser.add_argument("--timeout", type=int, default=300, help="segundos por etapa de testes")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout deve ser positivo")
    if any(t.startswith("-") for t in args.test):
        parser.error("--test deve ser nome de módulo ou teste")
    os.umask(0o077)
    try:
        return validate(args)
    except (ValidationError, OSError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Valida migração aditiva em cópia; nunca migra o banco informado como origem."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

if __package__:
    from .backup_db import BackupError, backup_database, check_integrity, readonly
else:
    from backup_db import BackupError, backup_database, check_integrity, readonly


class MigrationError(RuntimeError):
    pass


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def snapshot(conn):
    """Hash multiconjunto ordenado de valores visíveis, sem carregar tabelas na RAM."""
    objects = {tuple(r) for r in conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master")}
    tables = {}
    for name in sorted(r[1] for r in objects if r[0] == "table"):
        table = quote(name)
        columns = [quote(c[0]) for c in conn.execute(
            f"SELECT * FROM {table} LIMIT 0").description]
        order = ", ".join(f"typeof({c}), {c} COLLATE BINARY" for c in columns)
        digest = hashlib.sha256()
        count = 0
        for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order}"):
            digest.update((repr(tuple(row)) + "\n").encode("utf-8"))
            count += 1
        tables[name] = {"rows": count, "sha256": digest.hexdigest()}
    return objects, tables


def require(condition, message):
    if not condition:
        raise MigrationError(message)


def validate(source, run_dir, from_version, target_version, allowed, connect, migrate):
    """Apenas mudanças aditivas: objetos antigos e valores anteriores intactos."""
    require(0 <= from_version < target_version, "versões inválidas")
    require(bool(allowed), "declare os objetos novos esperados")
    backup = run_dir / "before.db"
    copy = run_dir / "after.db"
    report = {"status": "failed", "from_version": from_version,
              "target_version": target_version, "allowed": sorted(allowed),
              "source": str(source), "backup": str(backup), "copy": str(copy)}
    try:
        require(backup_database(source, backup) == from_version, "schema de origem inesperado")
        backup_database(backup, copy)
        with closing(readonly(backup)) as before, closing(connect(copy)) as after:
            old_objects, old_tables = snapshot(before)
            require(check_integrity(after) == from_version, "schema da cópia inesperado")
            require(migrate(after) == target_version, "retorno da migração inesperado")
            require(check_integrity(after) == target_version, "schema final inesperado")
            new_objects, new_tables = snapshot(after)
            removed = old_objects - new_objects
            added = {f"{r[0]}:{r[1]}" for r in new_objects - old_objects}
            report["removed_or_changed"] = sorted(f"{r[0]}:{r[1]}" for r in removed)
            report["added"] = sorted(added)
            report["changed_tables"] = sorted(name for name, state in old_tables.items()
                                              if new_tables.get(name) != state)
            require(not removed, "objetos antigos removidos ou modificados")
            require(added == set(allowed), "objetos adicionados diferem do contrato")
            require(not report["changed_tables"], "registros de tabelas existentes divergentes")
            # SQLite permite CREATE VIEW com referências inválidas: prepare cada nova view.
            for kind, name, _, _ in new_objects - old_objects:
                if kind == "view":
                    after.execute(f"SELECT * FROM {quote(name)} LIMIT 0").fetchall()
            require(migrate(after) == target_version, "retorno não idempotente")
            require(check_integrity(after) == target_version, "schema não idempotente")
            require(snapshot(after) == (new_objects, new_tables), "segunda migração alterou dados/schema")
            report["tables_preserved"] = len(old_tables)
            report["before_tables"] = old_tables
            report["after_tables"] = new_tables
            report["integrity"] = "ok"
            report["foreign_key_violations"] = 0
            report["idempotent"] = True
            report["status"] = "passed"
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        (run_dir / "resultado.json").write_text(
            json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--from-version", type=int, required=True)
    parser.add_argument("--target-version", type=int, required=True)
    parser.add_argument("--allow-object", action="append", required=True,
                        help="tipo:nome exato, repetir inclusive índices implícitos")
    parser.add_argument("--output-dir", type=Path, default=Path.home() / "Downloads")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        root = Path(__file__).resolve().parent.parent
        output = args.output_dir.expanduser().resolve(strict=True)
        require(not output.is_relative_to(root), "saída deve ficar fora do repositório")
        source = args.source.expanduser().resolve(strict=True)
        sys.path.insert(0, str(root))
        from intel.db import connect
        from intel.migrations import migrate
        run_dir = Path(tempfile.mkdtemp(prefix="intel-migracao-", dir=output))
        print(f"Relatórios: {run_dir}", flush=True)
        result = validate(source, run_dir, args.from_version, args.target_version,
                          set(args.allow_object), connect, migrate)
        print(f"Tabelas preservadas: {result['tables_preserved']}")
        print("VALIDAÇÃO APROVADA (somente cópia)")
        return 0
    except (OSError, sqlite3.Error, BackupError, MigrationError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

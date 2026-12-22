#!/usr/bin/env python3
"""Cria snapshot SQLite consistente, sem migrar nem sobrescrever o original."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import time


class BackupError(RuntimeError):
    pass


def readonly(path):
    return sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True)


def check_integrity(conn):
    if [r[0] for r in conn.execute("PRAGMA integrity_check")] != ["ok"]:
        raise BackupError("integrity_check falhou")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise BackupError("foreign_key_check encontrou violações")
    return conn.execute("PRAGMA user_version").fetchone()[0]


def backup_database(source, destination, timeout=60):
    """Reserva destino exclusivo; inclui transações confirmadas no WAL."""
    source = Path(source).expanduser().resolve(strict=True)
    destination = Path(destination).expanduser().absolute()
    if not source.is_file() or timeout <= 0:
        raise BackupError("origem inválida ou timeout não positivo")
    deadline = time.monotonic() + timeout

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise BackupError("tempo limite da cópia excedido")

    # O diretório de destino deve existir e ser controlado pelo usuário.
    # O_EXCL impede sobrescrita inclusive de links simbólicos.
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(destination) + suffix):
            raise BackupError("destino possui arquivo SQLite auxiliar preexistente")
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(readonly(source)) as src, closing(sqlite3.connect(destination)) as dst:
            src.backup(dst, pages=128, progress=progress, sleep=0.05)
            version = check_integrity(dst)
        return version
    except BaseException:
        # O destino foi criado exclusivamente por esta chamada.
        destination.unlink(missing_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        version = backup_database(args.source, args.output, args.timeout)
    except (OSError, sqlite3.Error, BackupError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    print(f"Backup: {args.output}\nSchema: {version}\nIntegridade: ok\nViolações FK: 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())

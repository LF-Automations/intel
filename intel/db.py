"""Acesso ao banco SQLite central."""

import contextlib
import os
import sqlite3
from pathlib import Path


def default_db_path() -> Path:
    """Caminho do banco.

    Ordem: variável INTEL_DB; senão $XDG_DATA_HOME/intel/intel.db;
    senão ~/.local/share/intel/intel.db.
    """
    custom = os.environ.get("INTEL_DB")
    if custom:
        return Path(custom).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "intel" / "intel.db"


def connect(path=None) -> sqlite3.Connection:
    """Abre (criando, se preciso) o banco em arquivo.

    A conexão fica em modo autocommit: toda escrita deve usar transaction().
    """
    usar_caminho_padrao = path is None and not os.environ.get("INTEL_DB")
    path = Path(path) if path is not None else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # O diretório padrão pertence exclusivamente ao intel; restrinja também
    # instalações antigas que tenham sido criadas com permissões permissivas.
    if usar_caminho_padrao:
        try:
            path.parent.chmod(0o700)
        except OSError:
            pass
    # Evita que o arquivo principal e os auxiliares WAL/SHM nasçam legíveis
    # por outros usuários locais, mesmo quando a umask do sistema é 022.
    mascara_anterior = os.umask(0o077)
    try:
        conn = sqlite3.connect(path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
    finally:
        os.umask(mascara_anterior)
    try:
        path.chmod(0o600)
        for sufixo in ("-wal", "-shm"):
            auxiliar = Path(str(path) + sufixo)
            if auxiliar.exists():
                auxiliar.chmod(0o600)
    except OSError:
        conn.close()
        raise
    return conn


@contextlib.contextmanager
def transaction(conn):
    """BEGIN IMMEDIATE ... COMMIT; tenta rollback também quando COMMIT falha."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except sqlite3.Error:
            # Preserva a exceção original; o chamador deve tratar a conexão
            # como potencialmente indisponível se o rollback também falhar.
            pass
        raise
    else:
        try:
            conn.execute("COMMIT")
        except BaseException:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise


def schema_version(conn) -> int:
    """Versão do schema gravada no banco (PRAGMA user_version)."""
    return conn.execute("PRAGMA user_version").fetchone()[0]

"""Abertura do banco central já com as migrações em dia (usada pelos comandos)."""

from intel.db import connect
from intel.migrations import migrate


def abrir_banco():
    conn = connect()
    try:
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn

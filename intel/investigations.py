"""Regras de negócio das investigações (cadastro, consulta e período)."""

import re
import sqlite3
from datetime import date

from intel.db import transaction

NOME_MAX = 100
_DATA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class InvestigationError(Exception):
    """Erro de regra de negócio; a mensagem é própria para mostrar ao usuário."""


def validar_data(valor, campo="data"):
    if valor is None or valor == "":
        return None
    if not isinstance(valor, str) or not _DATA_RE.fullmatch(valor):
        raise InvestigationError(f"{campo}: use o formato YYYY-MM-DD.")
    try:
        date.fromisoformat(valor)
    except ValueError:
        raise InvestigationError(f"{campo}: data inválida.") from None
    return valor


def validar_periodo(since=None, until=None, mode="strict"):
    since = validar_data(since, "--since")
    until = validar_data(until, "--until")
    if since and until and since > until:
        raise InvestigationError("--since não pode ser posterior a --until.")
    if mode not in ("strict", "priority"):
        raise InvestigationError("O modo temporal deve ser 'strict' ou 'priority'.")
    return since, until, mode


def _validar_nome(nome: str) -> str:
    nome = nome.strip()
    if not nome:
        raise InvestigationError("O nome da investigação não pode ser vazio.")
    if len(nome) > NOME_MAX:
        raise InvestigationError(f"O nome pode ter no máximo {NOME_MAX} caracteres.")
    if nome.isdecimal():
        raise InvestigationError("O nome não pode ser só números (seria confundido com o ID).")
    return nome


def _buscar_por_nome(conn, nome: str):
    alvo = nome.casefold()
    for linha in conn.execute("SELECT * FROM investigation ORDER BY id"):
        if linha["name"].casefold() == alvo:
            return linha
    return None


def criar(conn, nome: str, descricao: str = "", since=None, until=None,
          date_mode="strict") -> int:
    nome = _validar_nome(nome)
    since, until, date_mode = validar_periodo(since, until, date_mode)
    with transaction(conn):
        if _buscar_por_nome(conn, nome) is not None:
            raise InvestigationError(f"Já existe uma investigação chamada '{nome}'.")
        try:
            cursor = conn.execute(
                "INSERT INTO investigation(name, description, since_date, until_date, date_mode) "
                "VALUES (?, ?, ?, ?, ?)",
                (nome, descricao.strip(), since, until, date_mode),
            )
        except sqlite3.IntegrityError as exc:
            raise InvestigationError(f"Já existe uma investigação chamada '{nome}'.") from exc
        novo_id = cursor.lastrowid
    return novo_id


def definir_periodo(conn, ref, since=None, until=None, mode="strict"):
    since, until, mode = validar_periodo(since, until, mode)
    inv = obter(conn, str(ref))
    if inv is None:
        raise InvestigationError(f"Investigação não encontrada: {ref}")
    with transaction(conn):
        conn.execute(
            "UPDATE investigation SET since_date=?, until_date=?, date_mode=?, "
            "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id=?",
            (since, until, mode, inv["id"]),
        )


def obter(conn, ref: str):
    ref = ref.strip()
    if ref.isdecimal():
        return conn.execute("SELECT * FROM investigation WHERE id = ?", (int(ref),)).fetchone()
    return _buscar_por_nome(conn, ref)


def listar(conn):
    return conn.execute("SELECT * FROM investigation ORDER BY id").fetchall()

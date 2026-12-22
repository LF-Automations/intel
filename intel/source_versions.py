"""Versionamento imutável dos documentos que originam evidências.

O content_hash preserva a semântica histórica do INTEL (SHA-256 de título +
texto). O version_hash também considera metadados bibliográficos que alteram
a interpretação/rastreabilidade da fonte, mas ignora score e timestamps de
coleta, que variam entre buscas sem representar uma nova versão publicada.

As funções não abrem transações próprias: devem ser chamadas dentro da
transação que persiste a busca, cria a evidência ou executa o backfill.
"""

from __future__ import annotations

import hashlib
import json


_VERSION_FIELDS = (
    "kind",
    "url",
    "target_url",
    "title",
    "text",
    "author",
    "published_at",
    "language",
    "country_context",
    "source_id",
)


def calculate_content_hash(title: str | None, text: str | None) -> str:
    payload = f"{title or ''}\0{text or ''}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def calculate_version_hash(document) -> str:
    values = {field: document[field] for field in _VERSION_FIELDS}
    payload = json.dumps(
        values, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def ensure_current_version(conn, document_id: int) -> int:
    """Garante snapshot imutável e ponteiro atual; retorna o ID da versão.

    Deve ser chamada com a conexão já dentro de uma transação. A unicidade por
    (documento, version_hash) torna a operação idempotente.
    """
    if isinstance(document_id, bool) or not isinstance(document_id, int) or document_id <= 0:
        raise ValueError("document_id precisa ser um inteiro positivo.")
    if not conn.in_transaction:
        raise RuntimeError("ensure_current_version precisa ser chamada dentro de uma transação.")
    document = conn.execute(
        """SELECT id, kind, url, target_url, title, text, author, published_at,
                  language, country_context, source_id, content_hash, current_version_id
             FROM search_document WHERE id=?""",
        (document_id,),
    ).fetchone()
    if document is None:
        raise ValueError(f"Documento não encontrado: #{document_id}.")

    content_hash = calculate_content_hash(document["title"], document["text"])
    version_hash = calculate_version_hash(document)
    version = conn.execute(
        "SELECT id FROM search_document_version WHERE document_id=? AND version_hash=?",
        (document_id, version_hash),
    ).fetchone()
    if version is None:
        cursor = conn.execute(
            """INSERT INTO search_document_version
               (document_id, version_hash, content_hash, kind, url, target_url,
                title, text, author, published_at, language, country_context, source_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                document_id, version_hash, content_hash, document["kind"], document["url"],
                document["target_url"], document["title"] or "", document["text"] or "",
                document["author"] or "", document["published_at"], document["language"],
                document["country_context"], document["source_id"],
            ),
        )
        version_id = cursor.lastrowid
    else:
        version_id = version["id"]

    if document["content_hash"] != content_hash or document["current_version_id"] != version_id:
        conn.execute(
            """UPDATE search_document
                  SET content_hash=?, current_version_id=?,
                      updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                WHERE id=?""",
            (content_hash, version_id, document_id),
        )
    return version_id

"""Importação local de texto público fornecido manualmente pelo usuário.

Não acessa a URL, não faz scraping e não transmite conteúdo. O conteúdo é
versionado pelo hash para preservar capturas diferentes da mesma página.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from intel.competitors.identity import IdentityError, normalize_domain
from intel.hn_search import SearchHit, SearchResult
from intel.search_store import save_run

MAX_TEXT_BYTES = 256 * 1024


class ManualImportError(ValueError):
    """Erro de validação de uma importação manual."""


def _normalize_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise ManualImportError("Informe uma URL HTTP(S) válida (até 2048 caracteres).")
    raw = value.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw):
        raise ManualImportError("A URL contém espaços ou caracteres de controle.")
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urlsplit(raw)
        host = normalize_domain(raw)
        port = parsed.port
    except (ValueError, IdentityError):
        raise ManualImportError("A URL precisa usar HTTP(S) e conter um domínio público válido.") from None
    scheme = parsed.scheme.lower()
    netloc = host
    if port and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
        netloc = f"{host}:{port}"
    path = parsed.path or "/"
    return urlunsplit((scheme, netloc, path, parsed.query, ""))


def _normalize_published_at(value: str | None) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ManualImportError("published_at precisa ser YYYY-MM-DD ou ISO 8601.")
    raw = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return date.fromisoformat(raw).isoformat() + "T00:00:00Z"
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ManualImportError("published_at precisa ser uma data válida em ISO 8601.") from None


def import_text_document(
    conn, *, investigation_id: int, title: str, url: str,
    text_file: str | Path, published_at: str | None = None,
) -> dict:
    if isinstance(investigation_id, bool) or not isinstance(investigation_id, int) or investigation_id <= 0:
        raise ManualImportError("ID de investigação inválido.")
    if conn.execute("SELECT 1 FROM investigation WHERE id=?", (investigation_id,)).fetchone() is None:
        raise ManualImportError(f"Investigação não encontrada: #{investigation_id}.")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 300:
        raise ManualImportError("O título precisa ter entre 1 e 300 caracteres.")
    title = title.strip()
    url = _normalize_url(url)
    published_at = _normalize_published_at(published_at)

    path = Path(text_file).expanduser()
    try:
        if not path.is_file():
            raise ManualImportError("O arquivo informado não existe ou não é um arquivo regular.")
        size = path.stat().st_size
        if size <= 0 or size > MAX_TEXT_BYTES:
            raise ManualImportError(f"O texto precisa ter entre 1 byte e {MAX_TEXT_BYTES} bytes.")
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ManualImportError("O arquivo precisa estar codificado em UTF-8.") from None
    except OSError as exc:
        raise ManualImportError(f"Não foi possível ler o arquivo: {exc}") from None
    if not content.strip():
        raise ManualImportError("O arquivo não contém texto.")
    if len(content.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ManualImportError(f"O texto excede o limite de {MAX_TEXT_BYTES} bytes.")
    if any((ord(ch) < 32 and ch not in "\n\r\t") or ord(ch) == 127 for ch in content):
        raise ManualImportError("O texto contém caracteres de controle não permitidos.")
    content = content.strip()
    digest = hashlib.sha256(
        f"{url}\0{title}\0{content}".encode("utf-8")
    ).hexdigest()
    hit = SearchHit(
        external_id=digest, kind="manual_document", url=url, target_url=None,
        title=title, text=content, author="", published_at=published_at, score=None,
    )
    result = SearchResult(
        provider="manual_import", query=f"manual import: {title[:120]}",
        params={"method": "user_supplied_text", "published_at_provided": published_at is not None},
        total=1, hits=(hit,),
    )
    run_id = save_run(conn, result, investigation_id)
    row = conn.execute(
        "SELECT d.id, d.external_id, d.url, d.title, d.content_hash, s.name AS source_name "
        "FROM search_document d LEFT JOIN research_source s ON s.id=d.source_id "
        "WHERE d.provider='manual_import' AND d.external_id=?",
        (digest,),
    ).fetchone()
    if row is None:
        raise ManualImportError("A importação foi iniciada, mas o documento não foi localizado após persistência.")
    return {"run_id": run_id, "document": dict(row), "content_bytes": len(content.encode("utf-8"))}

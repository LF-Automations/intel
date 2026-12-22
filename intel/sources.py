"""Identidade normalizada das fontes de documentos."""

from urllib.parse import urlsplit


def source_identity(url: str | None, provider: str) -> tuple[str, str, str, str | None]:
    """Devolve (chave, nome, tipo, URL-base) sem confiar em caminhos da URL.

    A fonte representa o host que publicou o documento; o provedor representa
    o serviço usado para descobri-lo. Quando não há URL HTTP(S), usa-se uma
    fonte de fallback identificada pelo provedor.
    """
    raw = url if isinstance(url, str) else ""
    try:
        parsed = urlsplit(raw.strip())
        host = parsed.hostname
        if parsed.scheme.lower() in {"http", "https"} and host:
            host = host.encode("idna").decode("ascii").lower().rstrip(".")
            port = parsed.port
            if port and not ((parsed.scheme.lower() == "https" and port == 443)
                             or (parsed.scheme.lower() == "http" and port == 80)):
                host_key = f"{host}:{port}"
                netloc = f"{host}:{port}"
            else:
                host_key = host
                netloc = host
            scheme = parsed.scheme.lower()
            return host_key, host, "website", f"{scheme}://{netloc}"
    except (UnicodeError, ValueError):
        pass
    safe_provider = (provider or "unknown").strip().lower() or "unknown"
    return f"provider:{safe_provider}", safe_provider, "provider", None


def ensure_source(conn, url: str | None, provider: str) -> int:
    """Cria ou recupera fonte. Deve ser chamado dentro da transação do chamador."""
    key, name, source_type, base_url = source_identity(url, provider)
    conn.execute(
        "INSERT OR IGNORE INTO research_source(canonical_key, name, source_type, base_url) "
        "VALUES (?, ?, ?, ?)",
        (key, name, source_type, base_url),
    )
    row = conn.execute(
        "SELECT id FROM research_source WHERE canonical_key = ?", (key,)
    ).fetchone()
    return row["id"]

"""Busca geral na web via Tavily, integrada à governança e ao armazenamento local.

Somente search_depth=basic é usado (uma unidade de crédito por chamada no plano
atual documentado). Não solicita resposta gerada, imagens nem conteúdo bruto.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit

from intel import governance, safehttp
from intel.hn_search import SearchHit, SearchResult
from intel.safehttp import HttpPolicy, HttpStatusError

PROVIDER = "tavily"
HOST = "api.tavily.com"
API_URL = f"https://{HOST}/search"
QUERY_MAX = 400
LIMIT_MAX = 20
POLICY = HttpPolicy(
    allowed_schemes=("https",),
    allowed_ports=(443,),
    allowed_hosts=frozenset({HOST}),
    allowed_content_types=("application/json",),
    max_bytes=2_000_000,
    timeout=20,
    total_timeout=45,
    max_redirects=0,
    user_agent="intel-market-research/0.3 (public web research; sequential requests)",
)


class TavilySearchError(ValueError):
    """Falha de consulta ou resposta inválida da API Tavily."""


def validate_query(query: str) -> str:
    if not isinstance(query, str):
        raise TavilySearchError("A consulta Tavily precisa ser texto.")
    if any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in query):
        raise TavilySearchError("A consulta não pode conter caracteres de controle.")
    query = " ".join(query.split())
    if not query:
        raise TavilySearchError("A consulta não pode ser vazia.")
    if len(query) > QUERY_MAX:
        raise TavilySearchError(f"A consulta Tavily pode ter no máximo {QUERY_MAX} caracteres.")
    return query


def build_payload(query: str, *, limit: int = 8) -> dict:
    query = validate_query(query)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= LIMIT_MAX:
        raise TavilySearchError(f"max_results precisa estar entre 1 e {LIMIT_MAX}.")
    return {
        "query": query,
        "search_depth": "basic",
        "topic": "general",
        "max_results": limit,
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
        "include_usage": True,
    }


def _canonical_url(value: str) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parts = urlsplit(value.strip())
        if parts.scheme.lower() != "https" or not parts.hostname:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        host = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        port = parts.port
        if port not in (None, 443):
            return None
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return None
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            return None
        path = parts.path or "/"
        # Remove fragment; query string remains because some sites use it as page identity.
        return urlunsplit(("https", host, path, parts.query, ""))
    except (UnicodeError, ValueError):
        return None


def _published_at(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return date.fromisoformat(raw).isoformat() + "T00:00:00Z"
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError, OverflowError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_response(data: dict, query: str, *, limit: int = 8) -> SearchResult:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        detail = data.get("detail") if isinstance(data, dict) else None
        raise TavilySearchError(f"Resposta inesperada do Tavily (sem lista results): {detail or 'formato inválido'}")
    hits = []
    seen = set()
    invalid = 0
    duplicates = 0
    for raw in data["results"]:
        if not isinstance(raw, dict):
            invalid += 1
            continue
        url = _canonical_url(raw.get("url"))
        title = raw.get("title") if isinstance(raw.get("title"), str) else ""
        content = raw.get("raw_content") or raw.get("content") or ""
        if not url or not title.strip() or not isinstance(content, str) or not content.strip():
            invalid += 1
            continue
        if url in seen:
            duplicates += 1
            continue
        seen.add(url)
        score = raw.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 1:
            score_value = None
        else:
            score_value = int(round(float(score) * 100))
        external_id = hashlib.sha256(url.encode("utf-8")).hexdigest()
        hits.append(SearchHit(
            external_id=external_id,
            kind="webpage",
            url=url,
            target_url=None,
            title=title.strip()[:1000],
            text=" ".join(content.split())[:12000],
            author="",
            published_at=_published_at(raw.get("published_date")),
            score=score_value,
        ))
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    credits = usage.get("credits")
    if isinstance(credits, bool) or not isinstance(credits, int) or credits < 0:
        credits = None
    diagnostics = {
        "raw_items_received": len(data["results"]),
        "valid_items": len(hits),
        "invalid_items": invalid,
        "duplicates_in_page": duplicates,
        "credits_reported": credits,
        "search_depth": "basic",
        "total_scope": "current_page",
        "total_count_available": False,
    }
    return SearchResult(
        provider=PROVIDER,
        query=validate_query(query),
        params={"limit": limit, "search_depth": "basic", "include_raw_content": False,
                 "credits_reported": credits},
        total=len(hits),
        hits=tuple(hits),
        diagnostics=diagnostics,
    )


def search(
    conn, query: str, *, limit: int = 8, investigation_id: int | None = None,
    fetch=None, now=None, environ=None,
) -> SearchResult:
    query = validate_query(query)
    payload = build_payload(query, limit=limit)
    governance.authorize(
        conn, PROVIDER, {"credit": 1}, investigation_id=investigation_id,
        note=f"web search: {query[:100]}", now=now, environ=environ,
    )
    api_key = (environ if environ is not None else os.environ).get("TAVILY_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        if fetch is not None:
            data = fetch(API_URL, payload, headers)
        else:
            data = safehttp.post_json(API_URL, payload, POLICY, headers=headers)
    except HttpStatusError as exc:
        if exc.status == 429:
            raw = (getattr(exc, "headers", {}) or {}).get("retry-after", "")
            try:
                delay = int(raw)
            except (TypeError, ValueError):
                delay = 60
            delay = max(1, min(delay, 7 * 86400))
            governance.defer_provider(
                conn, PROVIDER, delay,
                "Tavily respondeu HTTP 429; pausa local aplicada.", now=now,
            )
            raise TavilySearchError(
                f"Tavily limitou as consultas (HTTP 429). Pausa local de {delay} segundo(s)."
            ) from exc
        if exc.status in (432, 433):
            raise TavilySearchError(
                f"Tavily recusou a consulta por limite/uso do plano (HTTP {exc.status}); verifique o painel."
            ) from exc
        if exc.status == 401:
            raise TavilySearchError("Chave Tavily inválida ou não autorizada (HTTP 401).") from exc
        raise TavilySearchError(f"Tavily retornou HTTP {exc.status}.") from exc
    except safehttp.HttpError as exc:
        raise TavilySearchError(f"Falha na chamada Tavily: {exc}") from exc
    return parse_response(data, query, limit=limit)

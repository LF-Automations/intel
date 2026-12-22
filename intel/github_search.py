"""Busca de issues públicas no GitHub REST API, sem autenticação obrigatória."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timezone
from urllib.parse import urlencode

from intel import governance, safehttp
from intel.hn_search import SearchHit, SearchResult
from intel.safehttp import HttpPolicy, HttpStatusError

PROVIDER = "github_issues"
HOST = "api.github.com"
API_URL = f"https://{HOST}/search/issues"
QUERY_MAX = 180
LIMIT_MAX = 50
SORTS = {"best", "comments", "created", "updated", "interactions", "reactions"}
POLICY = HttpPolicy(
    allowed_schemes=("https",),
    allowed_ports=(443,),
    allowed_hosts=frozenset({HOST}),
    allowed_content_types=("application/json",),
    max_bytes=2_000_000,
    timeout=15,
    total_timeout=30,
    max_redirects=0,
    user_agent="intel-pesquisa-pessoal/0.2 (public research; no bulk crawling)",
)


class SearchError(ValueError):
    """Entrada inválida, rate limit ou resposta inesperada do GitHub."""


def validate_query(query: str) -> str:
    if not isinstance(query, str):
        raise SearchError("A consulta do GitHub precisa ser um texto.")
    if any(ord(char) < 32 or 0x7F <= ord(char) <= 0x9F for char in query):
        raise SearchError("A consulta não pode conter caracteres de controle.")
    query = " ".join(query.split())
    if not query:
        raise SearchError("A consulta não pode ser vazia.")
    if len(query) > QUERY_MAX:
        raise SearchError(f"A consulta do GitHub pode ter no máximo {QUERY_MAX} caracteres.")
    return query


def _valid_date(value, field):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise SearchError(f"{field} precisa usar YYYY-MM-DD.")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise SearchError(f"{field} precisa ser uma data válida (YYYY-MM-DD).") from None


def build_url(query: str, *, limit=20, page=0, since=None, until=None,
              date_mode="strict", sort="best") -> str:
    query = validate_query(query)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= LIMIT_MAX:
        raise SearchError(f"O limite do GitHub precisa estar entre 1 e {LIMIT_MAX}.")
    if isinstance(page, bool) or not isinstance(page, int) or page < 0:
        raise SearchError("A página do GitHub precisa ser um inteiro não negativo.")
    if sort not in SORTS:
        raise SearchError(f"Ordenação inválida do GitHub: {sort}.")
    if date_mode not in ("strict", "priority"):
        raise SearchError("date_mode deve ser strict ou priority.")
    since = _valid_date(since, "since")
    until = _valid_date(until, "until")
    if since and until and since > until:
        raise SearchError("since não pode ser posterior a until.")

    terms = [query, "is:issue", "in:title,body"]
    if date_mode == "strict":
        if since:
            terms.append(f"created:>={since}")
        if until:
            terms.append(f"created:<={until}")
    params = {"q": " ".join(terms), "per_page": limit, "page": page + 1}
    if sort != "best":
        params["sort"] = sort
        params["order"] = "desc"
    return API_URL + "?" + urlencode(params)


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def parse_issue(raw) -> SearchHit | None:
    if not isinstance(raw, dict) or "pull_request" in raw:
        return None
    identifier = raw.get("id")
    if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
        return None
    identifier = str(identifier).strip()
    if not identifier or not identifier.isdigit():
        return None
    url = raw.get("html_url")
    if not isinstance(url, str) or not url.startswith("https://github.com/"):
        return None
    title = raw.get("title") if isinstance(raw.get("title"), str) else ""
    body = raw.get("body") if isinstance(raw.get("body"), str) else ""
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    author = user.get("login") if isinstance(user.get("login"), str) else ""
    return SearchHit(
        external_id=identifier,
        kind="issue",
        url=url,
        target_url=None,
        title=title[:1000],
        text=body[:12000],
        author=author[:200],
        published_at=_timestamp(raw.get("created_at")),
        # search/issues score is relevance metadata, not a vote count.
        score=None,
    )


def _decode_response(response):
    try:
        return json.loads(response.body.decode("utf-8"))
    except (AttributeError, UnicodeDecodeError, ValueError) as exc:
        raise SearchError("O GitHub retornou JSON inválido.") from exc


def _rate_limit_delay(headers: dict) -> int:
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    retry_after = headers.get("retry-after", "")
    if retry_after.isdigit():
        return max(1, min(int(retry_after), 7 * 86400))
    remaining = headers.get("x-ratelimit-remaining")
    reset = headers.get("x-ratelimit-reset")
    if remaining == "0" and reset and reset.isdigit():
        return max(1, min(int(reset) - int(datetime.now(timezone.utc).timestamp()), 7 * 86400))
    # HTTP 403/429 sem cabeçalho identificável pode ser secondary rate limit.
    return 60


def search(conn, query: str, *, limit=20, page=0, since=None, until=None,
           date_mode="strict", sort="best", investigation_id=None,
           fetch=None, now=None, environ=None, on_request_start=None) -> SearchResult:
    url = build_url(query, limit=limit, page=page, since=since, until=until,
                    date_mode=date_mode, sort=sort)
    query = validate_query(query)
    governance.authorize(
        conn, PROVIDER, {"request": 1}, investigation_id=investigation_id,
        note=f"issues: {query[:80]}", now=now, environ=environ,
    )
    headers = {}
    try:
        if fetch is not None:
            if on_request_start is not None:
                on_request_start()
            data = fetch(url, POLICY)
        else:
            request_options = {}
            if on_request_start is not None:
                request_options["on_request_start"] = on_request_start
            response = safehttp.fetch(
                url, POLICY,
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                **request_options,
            )
            headers = response.headers or {}
            data = _decode_response(response)
    except HttpStatusError as exc:
        if exc.status in (403, 429):
            delay = _rate_limit_delay(getattr(exc, "headers", {}))
            governance.defer_provider(
                conn, PROVIDER, delay,
                f"GitHub respondeu HTTP {exc.status}; aguardando rate limit.", now=now,
            )
            raise SearchError(
                f"GitHub limitou a busca (HTTP {exc.status}). Pausa local de {delay} segundo(s) registrada."
            ) from exc
        raise

    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise SearchError("Resposta inesperada do GitHub (sem lista items).")
    raw_items = data["items"]
    parsed = [parse_issue(item) for item in raw_items]
    valid = [hit for hit in parsed if hit is not None]
    seen = set()
    hits = []
    duplicates = 0
    temporal_drops = 0
    for hit in valid:
        if hit.external_id in seen:
            duplicates += 1
            continue
        seen.add(hit.external_id)
        day = hit.published_at[:10] if hit.published_at else None
        if date_mode == "strict" and ((since and (not day or day < since)) or
                                       (until and (not day or day > until))):
            temporal_drops += 1
            continue
        hits.append(hit)

    total = data.get("total_count")
    total_available = (
        isinstance(total, int) and not isinstance(total, bool) and total >= 0
    )
    if not total_available:
        total = len(hits)

    def header_int(name):
        raw = next((value for key, value in headers.items()
                    if str(key).lower() == name), None)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return None
        return value if value >= 0 else None

    diagnostics = {
        "raw_items_received": len(raw_items),
        "valid_items": len(valid),
        "invalid_items": len(raw_items) - len(valid),
        "duplicates_in_page": duplicates,
        "temporal_drops": temporal_drops,
        "unique_items_returned": len(hits),
        "incomplete_results": bool(data.get("incomplete_results", False)),
        "total_count_available": total_available,
        "total_scope": "search_count",
        "rate_limit_limit": header_int("x-ratelimit-limit"),
        "rate_limit_remaining": header_int("x-ratelimit-remaining"),
        "rate_limit_reset_epoch": header_int("x-ratelimit-reset"),
    }
    return SearchResult(
        provider=PROVIDER,
        query=query,
        params={
            "limit": limit, "page": page, "sort": sort,
            "since": since, "until": until, "date_mode": date_mode,
            "search_type": "issues", "incomplete_results": diagnostics["incomplete_results"],
        },
        total=total,
        hits=tuple(hits),
        diagnostics=diagnostics,
    )

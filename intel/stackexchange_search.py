"""Pesquisa perguntas públicas na API Stack Exchange v2.3."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from urllib.parse import urlencode

from intel import governance, safehttp
from intel.hn_search import SearchHit, SearchResult
from intel.safehttp import HttpPolicy, HttpStatusError
from intel.textutil import html_to_text

PROVIDER = "stackexchange"
HOST = "api.stackexchange.com"
API_URL = f"https://{HOST}/2.3/search/advanced"
QUERY_MAX = 180
LIMIT_MAX = 50
SITES = {
    "stackoverflow": "stackoverflow.com",
    "pt.stackoverflow": "pt.stackoverflow.com",
    "serverfault": "serverfault.com",
}
SORTS = {"relevance", "activity", "creation", "votes"}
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
    """Entrada inválida ou resposta inesperada da API Stack Exchange."""


def validate_query(query: str) -> str:
    if not isinstance(query, str):
        raise SearchError("A consulta Stack Exchange precisa ser um texto.")
    if any(ord(char) < 32 or 0x7F <= ord(char) <= 0x9F for char in query):
        raise SearchError("A consulta não pode conter caracteres de controle.")
    query = " ".join(query.split())
    if not query:
        raise SearchError("A consulta não pode ser vazia.")
    if len(query) > QUERY_MAX:
        raise SearchError(f"A consulta Stack Exchange pode ter no máximo {QUERY_MAX} caracteres.")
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


def _epoch_start(value):
    return int(datetime.combine(date.fromisoformat(value), time.min, tzinfo=timezone.utc).timestamp())


def _epoch_end(value):
    return int(datetime.combine(date.fromisoformat(value), time.max, tzinfo=timezone.utc).timestamp())


def build_url(query: str, *, site="stackoverflow", limit=20, page=0,
              since=None, until=None, date_mode="strict", sort="relevance") -> str:
    query = validate_query(query)
    if site not in SITES:
        raise SearchError(f"Site Stack Exchange não permitido: {site}.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= LIMIT_MAX:
        raise SearchError(f"O limite Stack Exchange precisa estar entre 1 e {LIMIT_MAX}.")
    if isinstance(page, bool) or not isinstance(page, int) or page < 0:
        raise SearchError("A página Stack Exchange precisa ser um inteiro não negativo.")
    if sort not in SORTS:
        raise SearchError(f"Ordenação Stack Exchange inválida: {sort}.")
    if date_mode not in ("strict", "priority"):
        raise SearchError("date_mode deve ser strict ou priority.")
    since = _valid_date(since, "since")
    until = _valid_date(until, "until")
    if since and until and since > until:
        raise SearchError("since não pode ser posterior a until.")

    params = {
        "site": site,
        "q": query,
        "page": page + 1,
        "pagesize": limit,
        "sort": sort,
        "order": "desc",
        # Inclui o corpo da pergunta; sem esse filtro o campo geralmente é omitido.
        "filter": "withbody",
    }
    if date_mode == "strict":
        if since:
            params["fromdate"] = _epoch_start(since)
        if until:
            params["todate"] = _epoch_end(until)
    return API_URL + "?" + urlencode(params)


def _timestamp(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def parse_question(raw, *, site="stackoverflow") -> SearchHit | None:
    if not isinstance(raw, dict) or site not in SITES:
        return None
    identifier = raw.get("question_id")
    if isinstance(identifier, bool) or not isinstance(identifier, int) or identifier <= 0:
        return None
    url = raw.get("link")
    if not isinstance(url, str) or not url.startswith(f"https://{SITES[site]}/"):
        return None
    title = raw.get("title") if isinstance(raw.get("title"), str) else ""
    body = raw.get("body") if isinstance(raw.get("body"), str) else ""
    owner = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
    author = owner.get("display_name") if isinstance(owner.get("display_name"), str) else ""
    tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
    safe_tags = [tag for tag in tags if isinstance(tag, str) and len(tag) <= 80][:20]
    text = html_to_text(body)[:12000]
    if safe_tags:
        text = (text + "\n\nTags: " + ", ".join(safe_tags)).strip()
    score = raw.get("score")
    if isinstance(score, bool) or not isinstance(score, int):
        score = None
    return SearchHit(
        external_id=str(identifier),
        kind="question",
        url=url,
        target_url=None,
        title=title[:1000],
        text=text,
        author=author[:200],
        published_at=_timestamp(raw.get("creation_date")),
        score=score,
    )


def _decode_response(response):
    try:
        return json.loads(response.body.decode("utf-8"))
    except (AttributeError, UnicodeDecodeError, ValueError) as exc:
        raise SearchError("Stack Exchange retornou JSON inválido.") from exc


def _cooldown_from_http(conn, exc, *, now=None):
    headers = {str(k).lower(): str(v) for k, v in getattr(exc, "headers", {}).items()}
    raw = headers.get("retry-after", "")
    delay = int(raw) if raw.isdigit() else 60
    delay = max(1, min(delay, 7 * 86400))
    governance.defer_provider(
        conn, PROVIDER, delay,
        f"Stack Exchange respondeu HTTP {exc.status}; pausa local aplicada.", now=now,
    )
    return delay


def search(conn, query: str, *, site="stackoverflow", limit=20, page=0,
           since=None, until=None, date_mode="strict", sort="relevance",
           investigation_id=None, fetch=None, now=None, environ=None,
           on_request_start=None) -> SearchResult:
    url = build_url(query, site=site, limit=limit, page=page, since=since,
                    until=until, date_mode=date_mode, sort=sort)
    query = validate_query(query)
    governance.authorize(
        conn, PROVIDER, {"request": 1}, investigation_id=investigation_id,
        note=f"stack:{site}:{query[:70]}", now=now, environ=environ,
    )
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
                url, POLICY, headers={"Accept": "application/json"},
                **request_options,
            )
            data = _decode_response(response)
    except HttpStatusError as exc:
        if exc.status in (403, 429):
            delay = _cooldown_from_http(conn, exc, now=now)
            raise SearchError(
                f"Stack Exchange limitou a busca (HTTP {exc.status}). "
                f"Pausa local de {delay} segundo(s) registrada."
            ) from exc
        raise

    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise SearchError("Resposta inesperada do Stack Exchange (sem lista items).")
    raw_items = data["items"]
    parsed = [parse_question(item, site=site) for item in raw_items]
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

    backoff = data.get("backoff")
    if isinstance(backoff, int) and not isinstance(backoff, bool) and 0 < backoff <= 7 * 86400:
        governance.defer_provider(
            conn, PROVIDER, backoff,
            "A resposta Stack Exchange definiu backoff obrigatório para o método de busca.",
            now=now,
        )
    quota_remaining = data.get("quota_remaining")
    if isinstance(quota_remaining, bool) or not isinstance(quota_remaining, int):
        quota_remaining = None
    quota_max = data.get("quota_max")
    if isinstance(quota_max, bool) or not isinstance(quota_max, int):
        quota_max = None

    diagnostics = {
        "raw_items_received": len(raw_items),
        "valid_items": len(valid),
        "invalid_items": len(raw_items) - len(valid),
        "duplicates_in_page": duplicates,
        "temporal_drops": temporal_drops,
        "unique_items_returned": len(hits),
        "has_more": bool(data.get("has_more", False)),
        "quota_remaining": quota_remaining,
        "quota_max": quota_max,
        "backoff_seconds": backoff if isinstance(backoff, int) and not isinstance(backoff, bool) else 0,
        # Stack Exchange informa has_more, não o total global de correspondências.
        "total_scope": "current_page",
    }
    return SearchResult(
        provider=PROVIDER,
        query=query,
        params={
            "site": site, "limit": limit, "page": page, "sort": sort,
            "since": since, "until": until, "date_mode": date_mode,
            "filter": "withbody",
        },
        # A API não fornece total global; guardamos apenas quantos itens vieram nesta página.
        total=len(raw_items),
        hits=tuple(hits),
        diagnostics=diagnostics,
    )

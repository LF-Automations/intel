"""Busca no Hacker News via API pública da Algolia (provedor 'hn_algolia').

Passa SEMPRE pelo portão de governança (autorização individual + cota local)
antes de qualquer requisição. Só o texto da consulta sai do computador.
O texto devolvido pelo provedor é DADO NÃO CONFIÁVEL: nunca é executado nem
tratado como instrução.
"""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlencode

from intel import governance, safehttp
from intel.safehttp import HttpPolicy
from intel.textutil import html_to_text

PROVIDER = "hn_algolia"
HOST = "hn.algolia.com"
API_URL = f"https://{HOST}/api/v1/search"
QUERY_MAX = 200
LIMIT_MAX = 50
TAGS = {"story": "story", "comment": "comment", "both": "(story,comment)"}

POLICY = HttpPolicy(
    allowed_schemes=("https",),
    allowed_ports=(443,),
    allowed_hosts=frozenset({HOST}),
    allowed_content_types=("application/json",),
    max_bytes=2_000_000,
    max_redirects=0,
)

_FMT = "%Y-%m-%dT%H:%M:%SZ"


class SearchError(Exception):
    """Entrada inválida ou resposta inesperada; mensagem própria para o usuário."""


@dataclass(frozen=True)
class SearchHit:
    external_id: str
    kind: str                  # story | comment | poll | other
    url: str                   # permalink no Hacker News
    target_url: str | None     # link externo da história (para coleta futura)
    title: str
    text: str
    author: str
    published_at: str | None
    score: int | None


@dataclass(frozen=True)
class SearchResult:
    provider: str
    query: str
    params: dict
    total: int
    hits: tuple
    diagnostics: dict | None = None


def _texto(valor) -> str:
    return valor if isinstance(valor, str) else ""


def _url_externa(valor) -> str | None:
    valor = _texto(valor).strip()
    return valor if valor.startswith(("http://", "https://")) else None


def _data(raw: dict) -> str | None:
    epoca = raw.get("created_at_i")
    if isinstance(epoca, int) and not isinstance(epoca, bool):
        try:
            return datetime.fromtimestamp(epoca, timezone.utc).strftime(_FMT)
        except (OverflowError, OSError, ValueError):
            return None
    criado = _texto(raw.get("created_at")).strip()
    if not criado:
        return None
    try:
        instante = datetime.fromisoformat(criado.replace("Z", "+00:00"))
        if instante.tzinfo is None:
            instante = instante.replace(tzinfo=timezone.utc)
        return instante.astimezone(timezone.utc).strftime(_FMT)
    except ValueError:
        return None


def _validar_data(valor, campo):
    if valor in (None, ""):
        return None
    if not isinstance(valor, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor):
        raise SearchError(f"{campo} precisa usar YYYY-MM-DD.")
    try:
        return date.fromisoformat(valor).isoformat()
    except ValueError:
        raise SearchError(f"{campo} precisa ser uma data válida no formato YYYY-MM-DD.") from None


def _epoch_inicio(valor):
    return int(datetime.combine(date.fromisoformat(valor), time.min, tzinfo=timezone.utc).timestamp())


def _epoch_fim(valor):
    dia_seguinte = date.fromisoformat(valor) + timedelta(days=1)
    return int(datetime.combine(dia_seguinte, time.min, tzinfo=timezone.utc).timestamp()) - 1


def _dentro_do_periodo(hit, since, until):
    # Data ausente não pode ser presumida como recente.
    if not hit.published_at:
        return False
    dia = hit.published_at[:10]
    return (since is None or dia >= since) and (until is None or dia <= until)


def parse_hit(raw) -> SearchHit | None:
    """Normaliza um resultado da Algolia. Devolve None se não houver objectID."""
    if not isinstance(raw, dict):
        return None
    oid = str(raw.get("objectID") or "").strip()
    if not oid:
        return None
    etiquetas = raw.get("_tags") if isinstance(raw.get("_tags"), list) else []
    if "comment" in etiquetas:
        tipo = "comment"
        titulo = _texto(raw.get("story_title"))
        texto = html_to_text(_texto(raw.get("comment_text")))
        alvo = _url_externa(raw.get("story_url"))
    else:
        tipo = "story" if "story" in etiquetas else "poll" if "poll" in etiquetas else "other"
        titulo = _texto(raw.get("title"))
        texto = html_to_text(_texto(raw.get("story_text")))
        alvo = _url_externa(raw.get("url"))
    pontos = raw.get("points")
    return SearchHit(
        external_id=oid,
        kind=tipo,
        url=f"https://news.ycombinator.com/item?id={oid}",
        target_url=alvo,
        title=titulo,
        text=texto,
        author=_texto(raw.get("author")),
        published_at=_data(raw),
        score=pontos if isinstance(pontos, int) and not isinstance(pontos, bool) else None,
    )


def validar_consulta(query: str) -> str:
    if isinstance(query, str) and any(
        (ord(c) < 32 or 0x7F <= ord(c) <= 0x9F) and not c.isspace()
        for c in query
    ):
        raise SearchError("A consulta não pode conter caracteres de controle.")
    query = " ".join((query or "").split())
    if not query:
        raise SearchError("A consulta não pode ser vazia.")
    if len(query) > QUERY_MAX:
        raise SearchError(f"A consulta pode ter no máximo {QUERY_MAX} caracteres.")
    return query


def build_url(query: str, tags: str, limit: int, *, page=0, since=None, until=None,
              date_mode="strict") -> str:
    if tags not in TAGS:
        raise SearchError(f"Tipo inválido: '{tags}'. Use: {', '.join(TAGS)}.")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= LIMIT_MAX:
        raise SearchError(f"O limite precisa estar entre 1 e {LIMIT_MAX}.")
    since = _validar_data(since, "--since")
    until = _validar_data(until, "--until")
    if since and until and since > until:
        raise SearchError("--since não pode ser posterior a --until.")
    if date_mode not in ("strict", "priority"):
        raise SearchError("--date-mode deve ser strict ou priority.")
    if not isinstance(page, int) or isinstance(page, bool) or page < 0:
        raise SearchError("A página precisa ser um inteiro maior ou igual a zero.")
    parametros = {"query": query, "tags": TAGS[tags], "hitsPerPage": limit}
    if page:
        parametros["page"] = page
    # O modo priority mantém o conjunto histórico; o período será usado para
    # orientar análises futuras. Strict filtra na API e novamente localmente.
    if date_mode == "strict":
        filtros = []
        if since:
            filtros.append(f"created_at_i>={_epoch_inicio(since)}")
        if until:
            filtros.append(f"created_at_i<={_epoch_fim(until)}")
        if filtros:
            parametros["numericFilters"] = ",".join(filtros)
    return API_URL + "?" + urlencode(parametros)


def search(conn, query: str, *, tags: str = "both", limit: int = 20, page: int = 0,
           investigation_id=None, since=None, until=None, date_mode="strict",
           fetch=None, now=None, environ=None, on_request_start=None) -> SearchResult:
    """Busca no Hacker News. Gasta 1 requisição da cota local de 'hn_algolia'.

    Levanta SearchError (entrada), GovernanceError (autorização/cota) ou
    HttpError (rede/resposta). A cota é registrada ANTES da requisição.
    """
    query = validar_consulta(query)
    since = _validar_data(since, "--since")
    until = _validar_data(until, "--until")
    if since and until and since > until:
        raise SearchError("--since não pode ser posterior a --until.")
    url = build_url(query, tags, limit, page=page, since=since, until=until,
                    date_mode=date_mode)
    governance.authorize(
        conn, PROVIDER, {"request": 1}, investigation_id=investigation_id,
        note=f"search: {query[:80]}", now=now, environ=environ)
    if fetch is not None:
        if on_request_start is not None:
            on_request_start()
        dados = fetch(url, POLICY)
    else:
        request_options = {}
        if on_request_start is not None:
            request_options["on_request_start"] = on_request_start
        dados = safehttp.get_json(url, POLICY, **request_options)
    if not isinstance(dados, dict) or not isinstance(dados.get("hits"), list):
        raise SearchError("Resposta inesperada do provedor (sem lista de resultados).")
    raw_items = dados["hits"]
    parsed_items = [parse_hit(raw) for raw in raw_items]
    valid_items = [hit for hit in parsed_items if hit is not None]
    invalid_items = len(raw_items) - len(valid_items)
    seen_ids = set()
    unique_items = []
    duplicate_items = 0
    for hit in valid_items:
        if hit.external_id in seen_ids:
            duplicate_items += 1
            continue
        seen_ids.add(hit.external_id)
        unique_items.append(hit)

    temporal_drops = 0
    if date_mode == "strict" and (since or until):
        filtered = [hit for hit in unique_items if _dentro_do_periodo(hit, since, until)]
        temporal_drops = len(unique_items) - len(filtered)
        unique_items = filtered
    hits = tuple(unique_items)
    total = dados.get("nbHits")
    parametros = {"tags": tags, "limit": limit}
    if page:
        parametros["page"] = page
    if since or until:
        parametros.update({"since": since, "until": until, "date_mode": date_mode})
    return SearchResult(
        provider=PROVIDER,
        query=query,
        params=parametros,
        total=total if isinstance(total, int) and not isinstance(total, bool) else len(hits),
        hits=hits,
        diagnostics={
            "raw_items_received": len(raw_items),
            "valid_items": len(valid_items),
            "invalid_items": invalid_items,
            "duplicates_in_page": duplicate_items,
            "temporal_drops": temporal_drops,
            "unique_items_returned": len(hits),
        },
    )


def params_json(result: SearchResult) -> str:
    return json.dumps(result.params, sort_keys=True)

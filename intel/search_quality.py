"""Diagnósticos heurísticos, não destrutivos, da qualidade de uma página de busca.

O módulo identifica sinais observáveis de ruído (autores automatizados, títulos
repetidos, baixa sobreposição lexical e concentração de autor). Nunca remove hits,
nunca promove um resultado a evidência e nunca declara relevância comercial.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from math import ceil


_STOPWORDS = {
    "a", "as", "o", "os", "de", "da", "das", "do", "dos", "e", "ou",
    "em", "no", "na", "nos", "nas", "com", "sem", "para", "por", "the",
    "a", "an", "and", "or", "of", "to", "in", "on", "with", "for",
}
_BOT_RE = re.compile(
    r"(?:\[bot\]|\bgithub[-_ ]actions\b|\bdependabot\b|\brenovate(?:bot)?\b|\bcodecov(?:-?bot)?\b)",
    re.IGNORECASE,
)


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _tokens(value: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]+", _fold(value))
        if len(token) > 1 and token not in _STOPWORDS
    }


def _title_fingerprint(value: str) -> str:
    return " ".join(sorted(_tokens(value)))


def assess_search_quality(query: str, hits) -> dict:
    """Resume sinais da página; preserva cada hit e evita um score de relevância enganoso."""
    hits = list(hits or [])
    count = len(hits)
    if count == 0:
        return {
            "status": "insufficient_sample",
            "method": "deterministic_non_destructive_diagnostics_v1",
            "hit_count": 0,
            "query_term_count": len(_tokens(query)),
            "mean_query_term_coverage_pct": None,
            "low_query_overlap_count": 0,
            "automated_author_count": 0,
            "repeated_title_items": 0,
            "repeated_title_groups": 0,
            "empty_content_count": 0,
            "top_author_share_pct": None,
            "warnings": ["no_results_to_assess"],
            "interpretation": "A página não contém resultados; isso não demonstra ausência do problema.",
            "discarded_hits": 0,
        }

    query_tokens = _tokens(query)
    author_counts = Counter()
    title_counts = Counter()
    coverages = []
    low_overlap = 0
    automated_authors = 0
    empty_content = 0

    for hit in hits:
        title = getattr(hit, "title", "") or ""
        body = getattr(hit, "text", "") or ""
        author = (getattr(hit, "author", "") or "").strip()
        content_tokens = _tokens(f"{title} {body}")
        if not title.strip() and not body.strip():
            empty_content += 1
        if title.strip():
            title_counts[_title_fingerprint(title)] += 1
        if author:
            author_counts[_fold(author)] += 1
        if author and _BOT_RE.search(author):
            automated_authors += 1
        if query_tokens:
            coverage = len(query_tokens & content_tokens) / len(query_tokens)
            coverages.append(coverage)
            if coverage < 0.5:
                low_overlap += 1

    repeated_title_items = sum(value - 1 for value in title_counts.values() if value > 1)
    repeated_title_groups = sum(1 for value in title_counts.values() if value > 1)
    top_author_count = max(author_counts.values(), default=0)
    top_author_share = top_author_count / count * 100 if author_counts else None
    mean_coverage = sum(coverages) / len(coverages) * 100 if coverages else None

    warnings = []
    if automated_authors:
        warnings.append("automated_authors_present")
    if repeated_title_items:
        warnings.append("repeated_titles_present")
    if count >= 3 and low_overlap >= max(2, ceil(count * 0.4)):
        warnings.append("high_low_query_overlap")
    if count >= 4 and top_author_share is not None and top_author_share >= 50:
        warnings.append("author_concentration")
    if empty_content >= ceil(count * 0.5):
        warnings.append("many_items_without_text")

    return {
        "status": "review" if warnings else "no_obvious_noise",
        "method": "deterministic_non_destructive_diagnostics_v1",
        "hit_count": count,
        "query_term_count": len(query_tokens),
        "mean_query_term_coverage_pct": round(mean_coverage, 1) if mean_coverage is not None else None,
        "low_query_overlap_count": low_overlap,
        "automated_author_count": automated_authors,
        "repeated_title_items": repeated_title_items,
        "repeated_title_groups": repeated_title_groups,
        "empty_content_count": empty_content,
        "top_author_share_pct": round(top_author_share, 1) if top_author_share is not None else None,
        "warnings": warnings,
        "interpretation": (
            "Sinais heurísticos de ruído exigem revisão; nenhum resultado foi descartado."
            if warnings else
            "Nenhum sinal forte foi detectado por estas regras; relevância ainda exige revisão humana."
        ),
        "discarded_hits": 0,
    }

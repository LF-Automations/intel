"""Descoberta e pesquisa competitiva automatizadas, com revisão humana.

As consultas são geradas deterministicamente a partir dos campos da oportunidade.
Resultados Tavily viram documentos/evidências needs_review; domínios prováveis
viram concorrentes candidate, nunca confirmados automaticamente.
"""

from __future__ import annotations

import dataclasses
import json
import re
import unicodedata
from urllib.parse import urlsplit

from intel import knowledge_store, search_store, tavily_search
from intel.competitors import store as competitor_store
from intel.hn_search import SearchHit
from intel.opportunities import store as opportunity_store
from intel.planner import discovery as planner_discovery


class MarketDiscoveryError(ValueError):
    """Erro de planejamento, coleta ou persistência da descoberta competitiva."""


_STOPWORDS = {
    "a", "as", "o", "os", "de", "da", "das", "do", "dos", "para", "por",
    "em", "no", "na", "nos", "nas", "com", "sem", "e", "ou", "um", "uma",
    "uns", "umas", "que", "podem", "pode", "precisam", "precisar", "gastar",
    "tempo", "manual", "manualmente", "hipotese", "investigar", "empresas",
    "empresa", "pequenas", "pequenos", "negocios", "negocio", "dados", "sua",
    "seus", "suas", "their", "the", "for", "and", "or", "of", "in", "on",
    "with", "a", "an", "to", "may", "need", "can", "could", "that", "this",
    "software", "solucao", "solucoes", "sistema", "sistemas", "ferramenta",
    "ferramentas", "plataforma", "plataformas", "automatizacao",
}

_TRANSLATIONS = {
    "conciliacao": "reconciliation",
    "pagamento": "payment",
    "pagamentos": "payments",
    "fatura": "invoice",
    "faturas": "invoices",
    "entrada": "entry",
    "digitacao": "data entry",
    "dados": "data",
    "automacao": "automation",
    "xrpl": "XRPL",
    "xrp": "XRP",
    "recebimento": "receiving",
    "receber": "receive",
    "contas": "accounts",
    "financeiro": "financial",
    "financeira": "financial",
    "financeiras": "financial",
    "financeiros": "financial",
    "prestadores": "service providers",
    "servicos": "services",
}

# Diretórios, redes sociais, fóruns e imprensa podem ser fontes úteis, mas não
# devem ser transformados automaticamente em entidades concorrentes.
_NON_VENDOR_DOMAINS = frozenset({
    "google.com", "bing.com", "duckduckgo.com", "g2.com", "capterra.com",
    "getapp.com", "softwareadvice.com", "trustradius.com", "producthunt.com",
    "alternativeto.net", "sourceforge.net", "crunchbase.com", "wikipedia.org",
    "reddit.com", "youtube.com", "linkedin.com", "facebook.com", "instagram.com",
    "x.com", "twitter.com", "medium.com", "substack.com", "dev.to", "github.com",
    "stackoverflow.com", "stackexchange.com", "techcrunch.com", "forbes.com",
    "businessinsider.com", "techradar.com", "zapier.com", "trustpilot.com",
    "glassdoor.com", "indeed.com", "wikipedia.org", "amazon.com",
    "b2bstack.com.br", "gartner.com", "softwarereviews.com",
    "schematichq.com", "peerspot.com", "caddi.com", "trycaddi.com",
})

_MULTI_LABEL_SUFFIXES = frozenset({
    "com.br", "org.br", "net.br", "gov.br", "edu.br", "com.au", "net.au",
    "org.au", "co.uk", "org.uk", "ac.uk", "com.mx", "com.ar", "com.co",
    "com.sg", "com.tr", "co.in", "com.my", "co.za", "com.pl", "com.tw",
})

_GENERIC_TITLE_TERMS = frozenset({
    "software", "platform", "plataforma", "invoice", "invoices", "fatura",
    "faturas", "automation", "automacao", "automação", "pricing", "precos",
    "preços", "plans", "planos", "features", "funcionalidades", "alternatives",
    "alternativas", "reviews", "avaliacoes", "avaliações", "best", "top",
    "guide", "guia", "what is", "o que e", "o que é", "solutions", "solucoes",
    "soluções", "management", "gestao", "gestão", "tools", "ferramentas",
    "payment", "payments", "pagamento", "pagamentos", "reconciliation",
    "reconciliação", "conciliacao", "conciliac", "capture", "captura",
    "processing", "processamento", "data", "entry", "entries", "ocr",
    "automated", "automático", "automatica", "automação", "automation",
    "accounts", "payable", "receivable", "scanning", "scanner", "teams",
    "finance", "financial", "extraction", "document",
    "ap", "ar", "solutions", "solution", "capture",
})


def _fold(value: str) -> str:
    folded = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def _keywords(value: str, *, maximum: int = 12) -> list[str]:
    words = re.findall(r"[\w.+#-]+", str(value or ""), flags=re.UNICODE)
    output = []
    seen = set()
    for word in words:
        normalized = _fold(word).strip("._+-")
        if len(normalized) < 2 or normalized in _STOPWORDS or normalized in seen:
            continue
        seen.add(normalized)
        output.append(word.strip())
        if len(output) >= maximum:
            break
    return output


def _english_terms(value: str) -> str:
    words = re.findall(r"[\w.+#-]+", str(value or ""), flags=re.UNICODE)
    translated = []
    for word in words:
        key = _fold(word).strip("._+-")
        translated.append(_TRANSLATIONS.get(key, word))
    return " ".join(translated)


def _limit(value, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise MarketDiscoveryError(f"{name} deve estar entre {minimum} e {maximum}.")
    return value


def _unique_terms(values) -> tuple[str, ...]:
    """Deduplica frases por forma normalizada, preservando a primeira grafia."""
    result = []
    seen = set()
    for value in values:
        value = " ".join(str(value or "").split()).strip()
        key = _fold(value)
        if value and key not in seen:
            seen.add(key)
            result.append(value)
    return tuple(result)


def _opportunity_search_profile(opportunity: dict) -> dict:
    """Deriva expansão semântica do catálogo de clusters do planner.

    Só usa campos estruturados da oportunidade e descrições de clusters ligados
    a ela. Anotações livres, justificativas internas e dados do banco não são
    enviados ao provedor de busca.
    """
    title = opportunity.get("title") or ""
    statement = opportunity.get("statement") or ""
    workflow = opportunity.get("workflow_context_hypothesis") or ""
    buyer = opportunity.get("buyer_hypothesis") or ""
    cluster_texts = []
    for cluster in opportunity.get("clusters") or ():
        if not isinstance(cluster, dict):
            continue
        cluster_texts.extend((cluster.get("label") or "", cluster.get("statement") or ""))
    # A categoria vem do problema/fluxo, não do perfil demográfico do comprador.
    # Incluir somente "pequenas empresas" acionaria o perfil amplo do planner e
    # misturaria quatro mercados sem evidência de que todos se aplicam à oportunidade.
    subject_brief = " ".join(part for part in (title, statement, workflow, *cluster_texts) if part)
    decomposition = planner_discovery.decompose_brief(subject_brief)
    cluster_ids = [
        cluster_id for cluster_id in decomposition.get("problem_clusters", [])
        if cluster_id in planner_discovery.CLUSTERS
    ]

    topic_text = subject_brief
    topic = " ".join(_keywords(topic_text, maximum=10))
    if not cluster_ids:
        # Fallback explícito: preserva o vocabulário original, sem criar
        # categorias, tradução ou âncoras artificiais para nicho desconhecido.
        return {
            "family": "generic", "profile_id": "unmapped_topic",
            "cluster_ids": [], "pt": topic, "en": _english_terms(topic),
            "anchors": {}, "market_anchor_groups": set(), "cluster_anchor_groups": {},
            "topic_terms": tuple(_keywords(topic_text, maximum=10)),
            "expected_business_flow": None,
        }

    pt_terms = []
    en_terms = []
    workflow_pt = []
    workflow_en = []
    anchors: dict[str, tuple[str, ...]] = {}
    market_anchor_groups = set()
    cluster_anchor_groups: dict[str, set[str]] = {}
    for cluster_id in cluster_ids:
        cluster = planner_discovery.cluster_definition(cluster_id)
        metadata = cluster.get("market_search") or {}
        aliases = tuple(cluster.get("aliases") or ())
        cluster_label = cluster.get("label") or ""
        category_terms = _unique_terms((*aliases, cluster_label))
        anchors[f"cluster:{cluster_id}"] = category_terms

        cluster_anchor_groups[cluster_id] = set((metadata.get("anchors") or {}).keys())
        for key, phrases in (metadata.get("anchors") or {}).items():
            # Grupos homônimos em diferentes clusters são unidos porque
            # representam o mesmo conceito de produto/fluxo.
            anchors[key] = _unique_terms((*anchors.get(key, ()), *phrases))
            market_anchor_groups.add(key)
        pt_terms.extend(metadata.get("pt_terms") or ())
        en_terms.extend(metadata.get("en_terms") or ())
        workflow_pt.extend(metadata.get("workflow_pt") or ())
        workflow_en.extend(metadata.get("workflow_en") or ())

    # Preserva identificadores próprios (ex.: XRPL, XRP, EBS, Elastic IP)
    # presentes na hipótese, mesmo quando a categoria principal é mais ampla.
    topic_terms = tuple(_keywords(topic_text, maximum=10))
    pt = _unique_terms((*pt_terms, topic))
    en = _unique_terms((*en_terms, _english_terms(topic)))

    normalized_brief = _fold(subject_brief)
    ap_signals = (
        "accounts payable", "contas a pagar", "supplier invoice", "supplier invoices",
        "vendor invoice", "vendor invoices", "fatura de fornecedor", "faturas de fornecedores",
        "invoice data capture", "captura de dados de faturas", "entrada de dados de faturas",
    )
    ar_signals = (
        "accounts receivable", "contas a receber", "customer invoicing",
        "invoice issuance", "invoice creation", "cobranca de clientes",
    )
    if any(planner_discovery._contains_phrase(normalized_brief, term) for term in ap_signals):
        expected_flow = "accounts_payable"
    elif any(planner_discovery._contains_phrase(normalized_brief, term) for term in ar_signals):
        expected_flow = "accounts_receivable"
    elif any(term in normalized_brief for term in ("payment reconciliation", "conciliacao de pagamentos", "conciliacao bancaria")):
        expected_flow = "payment_reconciliation"
    else:
        expected_flow = None

    return {
        "family": "planner_catalog", "profile_id": decomposition.get("profile_id"),
        "cluster_ids": cluster_ids,
        "pt": " ".join(pt), "en": " ".join(en),
        "workflow_pt": " ".join(_unique_terms(workflow_pt)),
        "workflow_en": " ".join(_unique_terms(workflow_en)),
        "anchors": anchors, "market_anchor_groups": market_anchor_groups,
        "cluster_anchor_groups": cluster_anchor_groups,
        "topic_terms": topic_terms, "expected_business_flow": expected_flow,
    }

def build_discovery_queries(
    conn, investigation_id: int, opportunity_id: int, *, max_queries: int = 5,
) -> list[dict]:
    """Monta consultas PT/EN focadas na categoria, sem chamar rede."""
    _limit(max_queries, "max_queries", 1, 8)
    opportunity = opportunity_store.get_opportunity(conn, investigation_id, opportunity_id)
    if opportunity is None:
        raise MarketDiscoveryError(
            f"Oportunidade #{opportunity_id} não encontrada na investigação #{investigation_id}."
        )
    title = opportunity.get("title") or ""
    statement = opportunity.get("statement") or ""
    buyer = opportunity.get("buyer_hypothesis") or ""
    geography = opportunity.get("geography_hypothesis") or ""
    profile = _opportunity_search_profile(opportunity)
    geography_term = geography.strip()[:80]
    buyer_terms = " ".join(_keywords(buyer, maximum=5))

    if profile["family"] == "planner_catalog":
        pt_terms = " ".join(profile["pt"].split()[:32])
        en_terms = " ".join(profile["en"].split()[:32])
        workflow_pt = " ".join(profile.get("workflow_pt", "").split()[:20])
        workflow_en = " ".join(profile.get("workflow_en", "").split()[:20])
        topic_terms = " ".join(profile.get("topic_terms", ()))
        candidates = [
            ("product_search", f'"{topic_terms or pt_terms}" {en_terms} software product platform'),
            ("alternatives_pt", f'{pt_terms} software produto alternativas fornecedores {geography_term}'),
            ("international_products", f'{en_terms} software products vendors integrations alternatives'),
            ("pricing", f'{en_terms} software pricing plans pricing model'),
            ("buyer_workflow", f'{workflow_pt} {workflow_en} {topic_terms} software workflow {buyer_terms} {geography_term}'),
        ]
    else:
        topic = " ".join(_keywords(" ".join((title, statement)), maximum=8))
        english_topic = _english_terms(topic)
        candidates = [
            ("product_search", f'"{topic}" software product platform'),
            ("alternatives", f"{topic} software alternatives competitors providers"),
            ("international_products", f"{english_topic} software products competitors alternatives"),
            ("pricing", f"{english_topic} SaaS software pricing plans"),
            ("buyer_workflow", f'{topic} software solutions {buyer_terms} {geography_term}'),
        ]

    queries = []
    seen = set()
    for kind, query in candidates:
        query = " ".join(query.split())[:tavily_search.QUERY_MAX]
        key = _fold(query)
        if key in seen or not query:
            continue
        seen.add(key)
        queries.append({"kind": kind, "query": query})
        if len(queries) >= max_queries:
            break
    return queries


def build_profile_queries(
    conn, investigation_id: int, competitor_id: int, *, max_queries: int = 5,
) -> list[dict]:
    _limit(max_queries, "max_queries", 1, 8)
    profile = competitor_store.get_competitor(conn, investigation_id, competitor_id)
    if profile is None:
        raise MarketDiscoveryError(
            f"Concorrente #{competitor_id} não encontrado na investigação #{investigation_id}."
        )
    relation = profile["relation"]
    name = relation["name"]
    domain = relation["primary_domain"]
    if not domain:
        raise MarketDiscoveryError(
            "O concorrente não possui domínio principal. Revise a identidade antes de pesquisar seu site."
        )
    candidates = [
        ("features", f"site:{domain} product features capabilities funcionalidades"),
        ("pricing", f"site:{domain} pricing plans prices preços planos"),
        ("integrations", f"site:{domain} integrations API ERP integrations integrações"),
        ("target_audience", f"site:{domain} customers industries small business público-alvo"),
        ("reviews", f'"{name}" reviews complaints alternatives avaliações reclamações'),
    ]
    return [{"kind": kind, "query": " ".join(query.split())[:tavily_search.QUERY_MAX]}
            for kind, query in candidates[:max_queries]]


def _registrable_domain(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
        if not host:
            return None
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except (UnicodeError, ValueError):
        return None
    labels = host.split(".")
    if len(labels) < 2:
        return None
    suffix2 = ".".join(labels[-2:])
    if suffix2 in _MULTI_LABEL_SUFFIXES and len(labels) >= 3:
        return ".".join(labels[-3:])
    return suffix2


def _is_generic_title_piece(value: str) -> bool:
    words = re.findall(r"[\w.+#-]+", _fold(value))
    if not words:
        return True
    generic = sum(word in _GENERIC_TITLE_TERMS for word in words)
    return generic / len(words) >= 0.40


def _domain_brand(domain: str) -> str:
    label = (domain or "").split(".")[0]
    label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", label).replace("-", " ").replace("_", " ")
    folded = label.casefold().replace(" ", "")
    for acronym in ("ocr", "api", "erp", "saas", "msp"):
        if folded.startswith(acronym) and len(folded) > len(acronym):
            remainder = folded[len(acronym):]
            return acronym.upper() + " " + remainder.title()
    return label.strip().title() or domain


def _candidate_identity(title: str, domain: str) -> dict:
    """Sugere a empresa pelo segmento de marca do título; nunca pelo título inteiro."""
    separator = re.compile(r"\s*(?:\||—|–|•|\s-\s|:\s)\s*")
    pieces = [
        piece.strip(" .|—–-:")
        for piece in separator.split((title or "").strip())
        if piece.strip(" .|—–-:")
    ]
    brand_pieces = [
        piece for piece in pieces
        if 2 <= len(piece) <= 64 and len(piece.split()) <= 4
        and not _is_generic_title_piece(piece)
    ] if len(pieces) > 1 else []
    if brand_pieces:
        # Preferir o segmento mais curto: os segmentos descritivos tendem a ser
        # maiores; a escolha continua apenas uma sugestão, não uma confirmação.
        brand = min(brand_pieces, key=lambda item: (len(item.split()), len(item)))
        labels = [piece for piece in pieces if piece != brand]
        page_label = max(labels, key=len) if labels else ""
        return {
            "name": brand,
            "basis": "title_brand_segment",
            "page_label": page_label,
        }
    return {
        "name": _domain_brand(domain),
        "basis": "domain_label",
        "page_label": "",
    }


def _candidate_name(title: str, domain: str) -> str:
    """Compatibilidade interna: retorna apenas a identidade candidata, não o título."""
    return _candidate_identity(title, domain)["name"]


def _is_excluded_domain(domain: str) -> bool:
    return any(domain == item or domain.endswith("." + item) for item in _NON_VENDOR_DOMAINS)


def _create_evidence(conn, investigation_id: int, run_id: int, hit, *, query_kind: str) -> int:
    row = conn.execute(
        "SELECT id FROM search_document WHERE provider=? AND external_id=?",
        (tavily_search.PROVIDER, hit.external_id),
    ).fetchone()
    if row is None:
        raise MarketDiscoveryError("O resultado foi salvo, mas o documento não foi localizado.")
    excerpt = (hit.text or hit.title).strip()[:4000]
    return knowledge_store.criar_evidencia(
        conn,
        investigation_id=investigation_id,
        document_id=row["id"],
        excerpt=excerpt,
        evidence_type="institutional_information",
        content_kind="unknown",
        context_scope="unknown",
        context=(
            f"Resultado de busca web Tavily; categoria da consulta: {query_kind}; "
            "trecho de resultado de busca, não extração integral da página."
        ),
        limitations=(
            "Resultado de busca automatizada; snippet pode resumir ou omitir contexto. "
            "Abra a URL original e confira identidade, escopo, data e conteúdo antes de aceitar."
        ),
        review_status="needs_review",
        classifier_name="intel-tavily-market-discovery",
        classifier_version="1.0.0",
        classification_method="search_result_snippet",
        matched_terms=(),
    )


_NON_PRODUCT_TITLE_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    r"\b(best|top\s+\d*|alternatives?|competitors?|comparison|reviews?|guide|what is|how to|versus|vs\.?)\b",
    r"\b(melhores|top\s+\d*|alternativas?|concorrentes?|comparativo|avaliações|reviews?|guia|o que é|como escolher|como funciona)\b",
    r"\b(pricing models?|modelos? de preços?|estratégias? de preços?)\b",
))
_NON_PRODUCT_PATH_SEGMENTS = frozenset({
    "blog", "news", "press", "resources", "resource", "articles", "article",
    "guides", "guide", "reviews", "review", "alternatives", "compare",
    "comparison", "category", "tag", "insights", "webinars", "events",
})
_PRODUCT_CUES = (
    "software", "platform", "plataforma", "app", "product", "produto", "pricing",
    "features", "funcionalidades", "invoice processing", "document capture",
    "accounts payable", "payment reconciliation", "reconciliation software",
    "automation software", "erp", "api", "SaaS",
)


def _page_type(hit) -> str:
    """Classifica a natureza provável da URL; não afirma que o produto existe."""
    title = _fold(hit.title or "")
    try:
        parsed = urlsplit(hit.url)
        segments = {segment.casefold() for segment in parsed.path.split("/") if segment}
    except ValueError:
        return "unknown"
    if any(pattern.search(title) for pattern in _NON_PRODUCT_TITLE_PATTERNS):
        return "editorial"
    if segments & _NON_PRODUCT_PATH_SEGMENTS:
        return "editorial"
    if segments & {"docs", "documentation", "developers", "developer", "api"}:
        return "documentation"
    if "pricing" in segments or "plans" in segments or "precos" in segments:
        return "pricing"
    if "product" in segments or "products" in segments:
        return "product"
    if "features" in segments or "feature" in segments:
        return "feature"
    if "solutions" in segments or "solution" in segments:
        return "solution"
    if parsed.path in ("", "/"):
        return "homepage"
    if any(term in title for term in (
        "invoice capture", "invoice scanning", "invoice processing",
        "document capture", "data extraction", "captura de faturas",
    )):
        return "feature"
    return "unknown"


def _page_looks_like_content(hit) -> bool:
    return _page_type(hit) in {"editorial", "directory"}


def _classify_business_flow(text: str, family: str | None = None) -> str:
    """Classifica AP/AR e fluxos de negócio sem depender de família hardcoded."""
    folded = _fold(text)
    normalized = re.sub(r"[^a-z0-9]+", " ", folded).strip()
    ap_patterns = (
        r"\baccounts payable\b", r"\bap automation\b", r"\bap invoice\b",
        r"\bvendor invoices?\b", r"\bsupplier invoices?\b",
        r"\bthree way match(?:ing)?\b", r"\bpurchase orders?\b",
        r"\bcontas a pagar\b", r"\bfaturas? de fornecedores\b",
    )
    ar_patterns = (
        r"\baccounts receivable\b", r"\breceivables?\b",
        r"\bcustomer invoicing\b", r"\binvoice creation\b",
        r"\binvoice issuance\b", r"\bfrom creation to collection\b",
        r"\bcollections? automation\b", r"\bcollect payments\b",
        r"\bcontas a receber\b", r"\bcobranca automatizada\b",
        r"\bfaturamento de clientes\b",
    )
    has_ap = any(re.search(pattern, normalized) for pattern in ap_patterns)
    has_ar = any(re.search(pattern, normalized) for pattern in ar_patterns)
    if has_ap and has_ar:
        return "general_finance"
    if has_ap:
        return "accounts_payable"
    if has_ar:
        return "accounts_receivable"
    reconciliation_terms = (
        "payment reconciliation", "bank reconciliation", "transaction reconciliation",
        "payment matching", "match payments", "conciliacao de pagamentos",
        "conciliacao bancaria", "conciliacao de transacoes", "conciliar pagamentos",
    )
    if any(_contains_market_phrase(normalized, term) for term in reconciliation_terms):
        return "payment_reconciliation"
    capture_terms = (
        "invoice capture", "invoice scanning", "document capture", "data extraction",
        "ocr", "optical character recognition", "captura de dados", "extracao de documentos",
    )
    if any(_contains_market_phrase(normalized, term) for term in capture_terms):
        return "document_capture"
    if any(token in normalized.split() for token in ("invoice", "fatura", "payment", "pagamento", "accounting", "contabilidade")):
        return "general_finance"
    return "unknown"


def _contains_market_phrase(text: str, phrase: str) -> bool:
    normalized_text = " ".join(re.findall(r"[a-z0-9]+", _fold(text)))
    normalized_phrase = " ".join(re.findall(r"[a-z0-9]+", _fold(phrase)))
    return bool(normalized_phrase) and f" {normalized_phrase} " in f" {normalized_text} "


def _anchor_matches(text: str, anchors: dict[str, tuple[str, ...]]) -> set[str]:
    found = set()
    for group, phrases in anchors.items():
        if any(_contains_market_phrase(text, phrase) for phrase in phrases):
            found.add(group)
    return found

def _candidate_relevance(hit, profile: dict) -> dict | None:
    """Só sugere entidade quando há categoria do planner, âncora e sinal de produto."""
    domain = _registrable_domain(hit.url)
    if not domain or _is_excluded_domain(domain):
        return None
    page_type = _page_type(hit)
    if page_type in {"editorial", "directory"}:
        return None
    text = f"{hit.title or ''} {hit.text or ''} {hit.url or ''}"
    anchors = _anchor_matches(text, profile.get("anchors", {}))
    family = profile.get("family")
    business_flow = _classify_business_flow(text, family)

    if family == "planner_catalog":
        cluster_anchor_groups = profile.get("cluster_anchor_groups", {})
        matched_cluster_ids = {
            cluster_id for cluster_id, group_names in cluster_anchor_groups.items()
            if f"cluster:{cluster_id}" in anchors and bool(anchors & set(group_names))
        }
        market_groups = anchors & set(profile.get("market_anchor_groups", ()))
        # Uma página precisa ligar-se ao alias de uma categoria e a uma âncora
        # dessa mesma categoria. Termos genéricos ou âncoras de outro cluster
        # não podem formar uma combinação artificial de relevância.
        relevant = bool(matched_cluster_ids)
        specific = bool(market_groups)
        expected_flow = profile.get("expected_business_flow")
        if expected_flow == "accounts_payable" and business_flow == "accounts_receivable":
            return None
        if expected_flow == "accounts_receivable" and business_flow == "accounts_payable":
            return None
        if expected_flow == "payment_reconciliation" and business_flow == "accounts_receivable":
            return None
    else:
        # Fallback não mapeado mantém rigor lexical, sem inventar expansão.
        topic_words = set(_fold(" ".join(profile.get("topic_terms", ())) or profile.get("pt", "")).split())
        text_words = set(_fold(text).split())
        overlap = topic_words & text_words
        relevant = len(overlap) >= 2
        specific = bool(overlap)

    folded_text = _fold(text)
    product_hits = [cue for cue in _PRODUCT_CUES if _contains_market_phrase(folded_text, cue)]
    if not relevant or not product_hits:
        return None
    path = urlsplit(hit.url).path.casefold()
    product_path = any(token in path for token in ("product", "platform", "features", "pricing", "solutions", "app"))
    score = 20 * len(anchors) + (12 if specific else 0) + min(15, 5 * len(product_hits))
    score += 8 if product_path else 0
    if business_flow == "accounts_payable":
        score += 18
    elif business_flow == "document_capture":
        score += 8
    elif business_flow == "payment_reconciliation":
        score += 8
    if page_type in {"product", "feature", "solution"}:
        score += 8
    elif page_type == "documentation":
        score -= 5
    if hit.score is not None:
        try:
            raw_score = float(hit.score)
            normalized_score = raw_score * 10 if 0 <= raw_score <= 1 else raw_score / 10
            score += max(0, min(10, int(round(normalized_score))))
        except (TypeError, ValueError):
            pass
    matched = sorted(anchors)
    identity = _candidate_identity(hit.title, domain)
    rationale = (
        f"Página classificada provisoriamente como {page_type}; fluxo provável={business_flow}; "
        f"clusters={', '.join(sorted(matched_cluster_ids)) if family == 'planner_catalog' else profile.get('profile_id', 'generic')}; "
        f"âncoras={', '.join(matched) or 'nenhuma'}; sinais={', '.join(product_hits[:4]) or 'nenhum'}. "
        "Classificação lexical pendente de verificação na fonte original."
    )
    return {
        "score": score, "anchors": matched, "product_signals": product_hits[:4],
        "domain": domain, "page_type": page_type, "business_flow": business_flow,
        "identity_candidate": identity["name"], "identity_basis": identity["basis"],
        "page_label": identity["page_label"], "rationale": rationale,
    }

def _candidate_from_hit(conn, investigation_id: int, opportunity_id: int, hit, evidence_id: int, profile: dict) -> tuple[int, dict] | None:
    relevance = _candidate_relevance(hit, profile)
    if relevance is None:
        return None
    domain = relevance["domain"]
    name = relevance["identity_candidate"]
    rationale = (
        f"Candidato provisório da descoberta Tavily para oportunidade #{opportunity_id}. "
        f"Pontuação lexical interna={relevance['score']} (não é probabilidade); "
        f"identidade sugerida={name} (base: {relevance['identity_basis']}); "
        f"fluxo provável={relevance['business_flow']}. "
        "Confirme a identidade na fonte original; título da página não é nome de empresa."
    )
    result = competitor_store.add_competitor(
        conn,
        investigation_id=investigation_id,
        name=name,
        domain=domain,
        classification="adjacent",
        confidence=0.20,
        rationale=rationale,
    )
    competitor_id = result["competitor"]["id"]
    _link_candidate_evidence(conn, investigation_id, competitor_id, evidence_id)
    document = conn.execute(
        "SELECT id FROM search_document WHERE provider=? AND external_id=?",
        (tavily_search.PROVIDER, hit.external_id),
    ).fetchone()
    if document is None:
        raise MarketDiscoveryError("Documento da página candidata não foi localizado.")
    competitor_store.add_discovered_page(
        conn,
        investigation_id=investigation_id,
        opportunity_id=opportunity_id,
        competitor_id=competitor_id,
        document_id=document["id"],
        page_type=relevance["page_type"],
        business_flow=relevance["business_flow"],
        identity_candidate=name,
        identity_basis=relevance["identity_basis"],
        page_label=relevance["page_label"],
        relevance_score=relevance["score"],
        rationale=relevance["rationale"],
    )
    relevance["competitor_id"] = competitor_id
    relevance["name"] = name
    return competitor_id, relevance


def _link_candidate_evidence(conn, investigation_id: int, competitor_id: int, evidence_id: int) -> None:
    existing = conn.execute(
        """SELECT cle.relation
             FROM competitor_link_evidence cle
             JOIN investigation_competitor ic
               ON ic.id=cle.relation_id AND ic.investigation_id=cle.investigation_id
            WHERE ic.investigation_id=? AND ic.competitor_id=? AND cle.evidence_id=?
            LIMIT 1""",
        (investigation_id, competitor_id, evidence_id),
    ).fetchone()
    if existing is None:
        competitor_store.add_relation_evidence(
            conn,
            investigation_id=investigation_id,
            competitor_id=competitor_id,
            evidence_id=evidence_id,
            relation="supports",
            rationale=(
                "Resultado passou por filtro lexical de aderência e sinais de produto; evidência permanece needs_review. "
                "Isto não confirma que a entidade seja concorrente direto."
            ),
        )


def _save_query_results(
    conn, investigation_id: int, opportunity_id: int | None, query_item: dict,
    result, *, profile_competitor_id: int | None = None, profile_domain: str | None = None,
) -> dict:
    tagged = dataclasses.replace(
        result,
        params={
            **result.params,
            "market_discovery": {
                "opportunity_id": opportunity_id,
                "query_kind": query_item["kind"],
                "target_competitor_id": profile_competitor_id,
            },
        },
    )
    run_id = search_store.save_run(conn, tagged, investigation_id)
    evidence_ids = []
    candidate_scores = {}
    fact_ids = set()
    opportunity_profile = None
    if profile_competitor_id is None and opportunity_id is not None:
        opportunity = opportunity_store.get_opportunity(conn, investigation_id, opportunity_id)
        opportunity_profile = _opportunity_search_profile(opportunity or {})
    attribute_for_kind = {
        "features": "feature",
        "pricing": "pricing",
        "integrations": "integration",
        "target_audience": "target_audience",
    }
    for hit in result.hits:
        evidence_id = _create_evidence(
            conn, investigation_id, run_id, hit, query_kind=query_item["kind"],
        )
        evidence_ids.append(evidence_id)
        if profile_competitor_id is None:
            candidate = _candidate_from_hit(
                conn, investigation_id, opportunity_id, hit, evidence_id, opportunity_profile or {},
            )
            if candidate is not None:
                candidate_id, relevance = candidate
                previous = candidate_scores.get(candidate_id)
                if previous is None or relevance["score"] > previous["score"]:
                    candidate_scores[candidate_id] = relevance
        else:
            is_official_domain = bool(
                profile_domain
                and _registrable_domain(hit.url) == _registrable_domain("https://" + profile_domain)
            )
            competitor_store.add_relation_evidence(
                conn,
                investigation_id=investigation_id,
                competitor_id=profile_competitor_id,
                evidence_id=evidence_id,
                relation=("supports" if is_official_domain and query_item["kind"] != "reviews" else "context"),
                rationale=(
                    "Fonte localizada na pesquisa automatizada; confira identidade, domínio oficial e se o trecho sustenta o fato."
                ),
            )
            attribute = attribute_for_kind.get(query_item["kind"])
            if attribute and profile_domain and _registrable_domain(hit.url) == _registrable_domain(
                "https://" + profile_domain
            ):
                existing = conn.execute(
                    """SELECT cf.id FROM competitor_fact cf
                       JOIN competitor_fact_evidence cfe ON cfe.fact_id=cf.id
                       WHERE cf.investigation_id=? AND cf.competitor_id=?
                         AND cf.attribute=? AND cfe.evidence_id=? LIMIT 1""",
                    (investigation_id, profile_competitor_id, attribute, evidence_id),
                ).fetchone()
                if existing:
                    fact_ids.add(existing["id"])
                else:
                    fact_id = competitor_store.add_fact(
                        conn,
                        investigation_id=investigation_id,
                        competitor_id=profile_competitor_id,
                        attribute=attribute,
                        value=(hit.text or hit.title).strip()[:1800],
                        evidence_ids=[evidence_id],
                        confidence=0.20,
                        notes=(
                            "Fato candidato sugerido automaticamente a partir de snippet de busca no domínio; "
                            "não foi verificado e precisa ser confrontado com a página original."
                        ),
                    )
                    fact_ids.add(fact_id)
    return {
        "search_run_id": run_id,
        "result_count": len(result.hits),
        "evidence_ids": evidence_ids,
        "candidate_ids": [item["competitor_id"] for item in sorted(
            candidate_scores.values(), key=lambda value: (-value["score"], value["domain"], value["competitor_id"])
        )],
        "candidate_rankings": sorted(
            candidate_scores.values(), key=lambda value: (-value["score"], value["domain"], value["competitor_id"])
        ),
        "fact_ids": sorted(fact_ids),
    }


def execute_competitor_discovery(
    conn, investigation_id: int, opportunity_id: int, *,
    max_queries: int = 5, max_results: int = 8, fetch=None, now=None, environ=None,
) -> dict:
    queries = build_discovery_queries(
        conn, investigation_id, opportunity_id, max_queries=max_queries,
    )
    summary = {"queries_completed": 0, "search_runs": [], "results": 0,
               "evidence_ids": set(), "candidate_scores": {}}
    try:
        for item in queries:  # Sequencial: controla RAM, custo e backoff.
            result = tavily_search.search(
                conn, item["query"], limit=max_results,
                investigation_id=investigation_id, fetch=fetch, now=now, environ=environ,
            )
            saved = _save_query_results(
                conn, investigation_id, opportunity_id, item, result,
            )
            summary["queries_completed"] += 1
            summary["search_runs"].append(saved["search_run_id"])
            summary["results"] += saved["result_count"]
            summary["evidence_ids"].update(saved["evidence_ids"])
            for ranking in saved["candidate_rankings"]:
                competitor_id = ranking["competitor_id"]
                previous = summary["candidate_scores"].get(competitor_id)
                if previous is None or ranking["score"] > previous["score"]:
                    summary["candidate_scores"][competitor_id] = ranking
    except Exception as exc:
        raise MarketDiscoveryError(
            f"Descoberta interrompida após {summary['queries_completed']} consulta(s): {exc}. "
            "Resultados já persistidos foram preservados; revise-os antes de repetir."
        ) from exc
    return {
        "queries_completed": summary["queries_completed"],
        "search_run_ids": summary["search_runs"],
        "results": summary["results"],
        "evidence_ids": sorted(summary["evidence_ids"]),
        "candidate_ids": [item["competitor_id"] for item in sorted(
            summary["candidate_scores"].values(), key=lambda value: (-value["score"], value["domain"], value["competitor_id"])
        )],
        "candidate_rankings": sorted(
            summary["candidate_scores"].values(), key=lambda value: (-value["score"], value["domain"], value["competitor_id"])
        ),
    }


def reprocess_saved_discovery(conn, investigation_id: int, opportunity_id: int) -> dict:
    """Reinterpreta resultados Tavily já salvos para uma oportunidade, sem rede/cota."""
    opportunity = opportunity_store.get_opportunity(conn, investigation_id, opportunity_id)
    if opportunity is None:
        raise MarketDiscoveryError(
            f"Oportunidade #{opportunity_id} não encontrada na investigação #{investigation_id}."
        )
    profile = _opportunity_search_profile(opportunity)
    runs = conn.execute(
        "SELECT id, params FROM search_run WHERE investigation_id=? AND provider=? ORDER BY id DESC",
        (investigation_id, tavily_search.PROVIDER),
    ).fetchall()
    matching_run_ids = []
    for run in runs:
        try:
            params = json.loads(run["params"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        metadata = params.get("market_discovery") if isinstance(params, dict) else None
        if (
            isinstance(metadata, dict)
            and metadata.get("opportunity_id") == opportunity_id
            and metadata.get("target_competitor_id") is None
        ):
            matching_run_ids.append(run["id"])
    if not matching_run_ids:
        return {
            "runs_processed": 0, "documents_processed": 0, "candidates": [],
            "pages_recorded": 0, "filtered": 0, "missing_evidence": 0,
        }

    placeholders = ",".join("?" for _ in matching_run_ids)
    hits = conn.execute(
        f"""SELECT sh.external_id, sh.kind, sh.url, sh.target_url, sh.title,
                   sh.text, sh.author, sh.published_at, sh.score, sh.document_id,
                   sd.title AS stored_title, sd.text AS stored_text
              FROM search_hit sh
              JOIN search_document sd ON sd.id=sh.document_id
             WHERE sh.run_id IN ({placeholders})
             ORDER BY sh.id DESC, COALESCE(sh.score, 0) DESC""",
        matching_run_ids,
    ).fetchall()

    seen_documents = set()
    candidate_scores = {}
    pages_recorded = 0
    filtered = 0
    missing_evidence = 0
    documents_processed = 0
    try:
        for row in hits:
            document_id = row["document_id"]
            if document_id in seen_documents:
                continue
            seen_documents.add(document_id)
            documents_processed += 1
            evidence_rows = conn.execute(
                """SELECT id FROM evidence
                    WHERE investigation_id=? AND document_id=?
                      AND context LIKE '%Tavily%'
                      AND review_status <> 'rejected'
                    ORDER BY id""",
                (investigation_id, document_id),
            ).fetchall()
            if not evidence_rows:
                missing_evidence += 1
                continue
            hit = SearchHit(
                external_id=row["external_id"], kind=row["kind"], url=row["url"],
                target_url=row["target_url"], title=row["stored_title"] or row["title"],
                text=row["stored_text"] or row["text"], author=row["author"],
                published_at=row["published_at"], score=row["score"],
            )
            relevance = _candidate_relevance(hit, profile)
            if relevance is None:
                filtered += 1
                continue
            competitor_id, saved_relevance = _candidate_from_hit(
                conn, investigation_id, opportunity_id, hit,
                evidence_rows[0]["id"], profile,
            )
            for evidence in evidence_rows[1:]:
                _link_candidate_evidence(
                    conn, investigation_id, competitor_id, evidence["id"],
                )
            pages_recorded += 1
            previous = candidate_scores.get(competitor_id)
            if previous is None or saved_relevance["score"] > previous["score"]:
                candidate_scores[competitor_id] = saved_relevance
    except Exception as exc:
        raise MarketDiscoveryError(
            f"Reinterpretação local interrompida após {documents_processed} documento(s): {exc}. "
            "As alterações já persistidas foram preservadas; corrija a causa antes de repetir."
        ) from exc

    rankings = sorted(
        candidate_scores.values(),
        key=lambda item: (-item["score"], item["domain"], item["competitor_id"]),
    )
    return {
        "runs_processed": len(matching_run_ids),
        "documents_processed": documents_processed,
        "candidates": rankings,
        "pages_recorded": pages_recorded,
        "filtered": filtered,
        "missing_evidence": missing_evidence,
    }


def execute_competitor_research(
    conn, investigation_id: int, competitor_id: int, *,
    max_queries: int = 5, max_results: int = 6, fetch=None, now=None, environ=None,
) -> dict:
    profile = competitor_store.get_competitor(conn, investigation_id, competitor_id)
    if profile is None:
        raise MarketDiscoveryError(
            f"Concorrente #{competitor_id} não encontrado na investigação #{investigation_id}."
        )
    queries = build_profile_queries(
        conn, investigation_id, competitor_id, max_queries=max_queries,
    )
    # A oportunidade é vinculada pelo primeiro contexto que originou o cadastro;
    # para pesquisa de perfil, usa-se a primeira oportunidade ativa da investigação
    # apenas como metadado opcional de pesquisa.
    opportunity_id = None
    profile_domain = profile["relation"]["primary_domain"]
    summary = {"queries_completed": 0, "search_runs": [], "results": 0,
               "evidence_ids": set(), "fact_ids": set()}
    try:
        for item in queries:
            result = tavily_search.search(
                conn, item["query"], limit=max_results,
                investigation_id=investigation_id, fetch=fetch, now=now, environ=environ,
            )
            saved = _save_query_results(
                conn, investigation_id, opportunity_id, item, result,
                profile_competitor_id=competitor_id, profile_domain=profile_domain,
            )
            summary["queries_completed"] += 1
            summary["search_runs"].append(saved["search_run_id"])
            summary["results"] += saved["result_count"]
            summary["evidence_ids"].update(saved["evidence_ids"])
            summary["fact_ids"].update(saved["fact_ids"])
    except Exception as exc:
        raise MarketDiscoveryError(
            f"Pesquisa interrompida após {summary['queries_completed']} consulta(s): {exc}. "
            "Resultados já persistidos foram preservados; revise-os antes de repetir."
        ) from exc
    return {
        "queries_completed": summary["queries_completed"],
        "search_run_ids": summary["search_runs"],
        "results": summary["results"],
        "evidence_ids": sorted(summary["evidence_ids"]),
        "fact_ids": sorted(summary["fact_ids"]),
    }

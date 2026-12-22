"""Classificador lexical determinístico para documentos coletados.

As saídas são apenas evidências candidatas e sempre exigem revisão humana.
A pontuação registrada mede força heurística das regras, não probabilidade
estatística, prevalência do problema ou disposição de pagar.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone

from intel import knowledge_store
from intel.db import transaction

CLASSIFIER_NAME = "intel-deterministic-rules"
CLASSIFIER_VERSION = "1.3.0"
MAX_EVIDENCE_PER_DOCUMENT = 3

_PROMOTIONAL_PHRASES = (
    "check out my app", "check out our app", "try my app", "try our app",
    "sign up for my", "sign up for our", "available now", "get started today",
    "buy now", "subscribe now", "use my product", "use our product",
    "confira meu aplicativo", "experimente meu aplicativo", "assine agora",
    "comece agora", "disponivel agora",
)

# Expressões intencionalmente pequenas e legíveis. Uma regra lexical não
# compreende ironia, negação complexa, contexto da conversa ou representatividade.
_RULES = {
    "product_launch": (
        "show hn", "just launched", "we launched", "launched", "launching",
        "introducing", "product launch", "lancamento", "novo produto",
    ),
    # Autopromoção exige um sinal explícito de divulgação/convite comercial.
    # Relatar que está desenvolvendo algo é contexto, não promoção por si só.
    "self_promotion": _PROMOTIONAL_PHRASES + ("disponível agora",),
    "feature_request": (
        # Rótulos/templates como "feature request" não são pedidos por si sós.
        # Exigir uma ação explícita ou uma lacuna de capacidade concreta.
        "please add", "would be nice", "would love", "feature request",
        "missing feature", "need this feature", "wish it had", "can you add",
        "does not have tools", "doesn't have tools", "missing tools", "lacks support for",
        "missing support for", "not exposed", "nao tem ferramentas",
        "não tem ferramentas", "nao possui ferramentas", "não possui ferramentas",
        "falta uma ferramenta", "faltam ferramentas", "falta suporte",
        "gostaria que", "seria bom", "preciso de uma funcionalidade",
        "falta uma funcionalidade", "adicionem",
    ),
    "product_complaint": (
        # "complaint" isolado aparece em nomes de atividades (ex.: complaint routing),
        # e "doesn't work" também descreve dúvidas técnicas de implementação.
        # Aqui ficam sinais explícitos de insatisfação com fornecedor/produto.
        "bad support", "poor support", "unexpected fees", "hidden fees", "overpriced",
        "i want to complain", "i filed a complaint", "customer complaint about",
        "not worth the price", "charged me incorrectly", "is broken for our team",
        "was broken for our team", "keeps breaking for customers",
        "broken integration for our business", "buggy service", "unreliable service",
        "terrible service", "reclamação sobre", "reclamacao sobre",
        "suporte ruim", "não funciona", "nao funciona", "taxas inesperadas",
        "cobrança indevida", "cobranca indevida", "muito caro",
    ),
    "positive_experience": (
        "works well", "working well", "solved my problem", "problem solved",
        "happy with", "satisfied with", "great experience", "highly recommend",
        "funciona bem", "resolveu meu problema", "estou satisfeito",
        "muito satisfeito", "recomendo",
    ),
    "negative_experience": (
        "waste of time", "wasting time", "time-consuming", "time consuming",
        "tedious", "frustrating", "frustrated", "ghosting invoices", "late payment",
        "overdue invoice", "lost time", "takes too much time", "take too much time",
        "takes too long", "taking too long", "too much time", "perdi tempo", "demorado", "frustrante",
        "atraso no pagamento", "pagamento atrasado", "dor de cabeça", "dor de cabeca",
    ),
    "problem_report": (
        "pain point", "struggling with", "difficulty", "difficult to",
        "doesn't work", "does not work", "isn't working", "is not working",
        "not working", "does not function", "doesn't function",
        "manual process", "repetitive task", "hard to keep up", "hard to maintain",
        "hard to manage", "hard to reconcile", "hard to track", "manually match",
        "manual matching", "error-prone", "error prone", "problem with",
        "not receiving", "not arriving", "does not arrive", "doesn't arrive",
        "do not arrive", "fail to arrive", "not delivered", "not being delivered",
        "does not receive", "doesn't receive", "messages are not delivered",
        "nao chegam", "não chegam", "nao recebe", "não recebe", "nao chega", "não chega",
        "problema com", "dificuldade", "processo manual", "trabalho repetitivo",
        "dificil de manter", "difícil de manter", "dificil de gerenciar",
        "difícil de gerenciar", "dificuldade para", "complicado",
    ),
    # Não usar expressões modais genéricas como "pode ser" ou "could be":
    # além de vagas, podem aparecer em frases negativas/explicativas.
    "opinion_hypothesis": (
        "i think", "i suspect", "my guess", "in my opinion", "my hypothesis",
        "acho que", "na minha opinião", "na minha opiniao",
        "minha hipótese", "minha hipotese",
    ),
}

# Em empate, prioriza categorias mais específicas em vez de classificar tudo
# como problema genérico.
_PRIORITY = {
    "product_launch": 0,
    "self_promotion": 1,
    "feature_request": 2,
    "product_complaint": 3,
    "positive_experience": 4,
    "negative_experience": 5,
    "problem_report": 6,
    "opinion_hypothesis": 7,
}

_THEME_RULES = {
    "billing": ("invoice", "invoicing", "fatura", "faturamento", "cobranca", "cobrança"),
    "payments": ("payment", "payments", "paid", "pagamento", "recebimento", "receber"),
    "pricing": ("price", "pricing", "fee", "cost", "preco", "preço", "taxa", "custo"),
    "inventory": ("inventory", "stock", "estoque", "inventario", "inventário"),
    "integration": ("integration", "integrate", "api", "webhook", "whatsapp", "mcp", "integração", "integracao"),
    "automation": ("automation", "automate", "automacao", "automação", "manual process"),
    "operations": ("workflow", "operations", "operational", "processo", "operacional"),
}


def _normalize(value: str) -> str:
    """Normaliza acentos e pontuação para comparar expressões lexicais."""
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^\w]+", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def _contains_phrase(text: str, phrase: str) -> bool:
    phrase = _normalize(phrase)
    if not phrase:
        return False
    # Busca por sequência de palavras, evitando, por exemplo, "pain" dentro
    # de "painting". A normalização também trata hífens e pontuação.
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(part) for part in phrase.split()) + r"(?!\w)"
    return re.search(pattern, text) is not None


def _normalized_with_offsets(value: str) -> tuple[str, list[tuple[int, int]]]:
    """Normaliza texto mantendo o mapa de caracteres para recortes fiéis."""
    output: list[str] = []
    offsets: list[tuple[int, int]] = []
    for index, original in enumerate(value):
        decomposed = unicodedata.normalize("NFKD", original.casefold())
        for char in decomposed:
            if unicodedata.combining(char):
                continue
            if char.isalnum() or char == "_":
                output.append(char)
                offsets.append((index, index + 1))
            elif output and output[-1] != " ":
                output.append(" ")
                offsets.append((index, index + 1))
    while output and output[-1] == " ":
        output.pop()
        offsets.pop()
    while output and output[0] == " ":
        output.pop(0)
        offsets.pop(0)
    return "".join(output), offsets


def _find_phrase_span(value: str, phrases: list[str]) -> tuple[int, int] | None:
    normalized, offsets = _normalized_with_offsets(value)
    for phrase in phrases:
        normalized_phrase = _normalize(phrase)
        if not normalized_phrase:
            continue
        pattern = r"(?<!\w)" + r"\s+".join(
            re.escape(part) for part in normalized_phrase.split()
        ) + r"(?!\w)"
        match = re.search(pattern, normalized)
        if match and offsets:
            return offsets[match.start()][0], offsets[match.end() - 1][1]
    return None


def _strip_non_prose_markup(value: str) -> str:
    """Remove material Markdown que não deve funcionar como afirmação.

    Texto de links, destinos, referências, URLs e código inline podem conter
    palavras como "broken" sem que o autor esteja afirmando que algo falhou.
    O trecho original continua preservado para auditoria; esta versão limpa é
    usada apenas para classificação.
    """
    if not isinstance(value, str) or not value:
        return ""
    text = value
    # Definições de links de referência: [id]: https://...
    text = re.sub(r"(?m)^\s{0,3}\[[^\]]+\]:\s*\S.*$", " ", text)
    # Imagens e links inline/referenciados: remove também o rótulo visível.
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[[^\]]+\]\[[^\]]*\]", " ", text)
    text = re.sub(r"\[[^\]]+\]\([^)]*\)", " ", text)
    # Código inline e URLs não são prosa de relato.
    text = re.sub(r"`+[^`]*`+", " ", text)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<https?://[^>]+>", " ", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _is_non_actionable_template_prompt(text: str) -> bool:
    """Detecta perguntas padrão de formulário, não pedidos do autor."""
    normalized = _normalize(_strip_non_prose_markup(text))
    prompts = (
        "is there an existing issue or feature request for this",
        "is there an existing feature request for this",
        "do you have an existing issue or feature request",
        "have you checked for an existing issue or feature request",
    )
    return any(_contains_phrase(normalized, phrase) for phrase in prompts)


def _has_firsthand_marker(text: str) -> bool:
    normalized = _normalize(text)
    markers = (
        "i", "i am", "i have", "i spent", "i lost", "we", "we are", "we have",
        "our team", "our business", "my team", "my business", "in my experience",
        "for me", "eu", "tenho", "estou", "passei", "perdi", "nossa equipe",
        "nosso time", "minha equipe", "minha empresa", "para mim",
        "na minha empresa", "no nosso negocio", "no nosso negócio",
    )
    return any(_contains_phrase(normalized, marker) for marker in markers)


def _infer_context_scope(document: dict, text: str, content_kind: str = "unknown") -> str:
    """Identifica o domínio do trecho sem presumir aderência ao mercado-alvo."""
    if content_kind == "technical_implementation_question":
        return "software_implementation"
    normalized = _normalize(text)
    technical = (
        "mcp", "api", "webhook", "sdk", "python", "javascript", "typescript",
        "github actions", "ci cd", "runtime", "vercel", "rustup", "compiler",
        "dependency", "dependencies", "package", "repository", "endpoint",
        "server", "script", "mock provider", "cloud api", "integration",
        "integração", "integracao", "deploy", "deployment", "build pipeline",
        "workflow yaml", "pull request", "commit", "codebase",
    )
    project_process = (
        "qa checklist", "quality assurance", "176 steps", "checklist",
        "test plan", "acceptance criteria", "sprint", "epic", "deliverables",
        "project phases", "project planning", "release plan",
    )
    business_workflow = (
        "invoice", "invoicing", "fatura", "faturamento", "accounting system",
        "accounts payable", "accounts receivable", "reconciliation", "payments",
        "transactions", "sales", "leads", "inventory", "stock", "orders",
        "customer service", "appointments", "nota fiscal", "estoque",
        "pagamentos", "conciliação", "conciliacao", "vendedores", "clientes",
    )
    if any(_contains_phrase(normalized, phrase) for phrase in technical):
        return "software_implementation"
    if any(_contains_phrase(normalized, phrase) for phrase in project_process):
        return "project_process"
    if any(_contains_phrase(normalized, phrase) for phrase in business_workflow):
        return "business_workflow"
    return "unknown"


def _split_sentences(value: str) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        return []
    # As quebras de linha de listas Markdown delimitam itens; frases de um
    # mesmo parágrafo permanecem separáveis por pontuação terminal.
    parts = re.split(r"(?<=[.!?])\s+|\n+", value.strip())
    return [part.strip() for part in parts if part.strip()]


def _is_context_heading(value: str) -> bool:
    normalized = _normalize(value)
    return normalized in {
        "problem", "the problem", "problema", "pain point", "problem pain point",
        "problem statement", "context", "summary", "description", "why",
        "dor", "dor do cliente", "ponto de dor",
    }


def _markdown_paragraphs(value: str) -> list[tuple[str, str]]:
    """Retorna (cabeçalho contextual, parágrafo), ignorando blocos de código.

    Cabeçalhos não são evidências isoladas. Quando são rótulos como
    "## Problema" ou "### Problem / Pain Point", são anexados ao parágrafo
    seguinte para preservar o contexto da fonte.
    """
    if not isinstance(value, str) or not value.strip():
        return []
    lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    paragraphs: list[tuple[str, str]] = []
    current: list[str] = []
    pending_heading = ""
    in_fence = False

    def flush() -> None:
        nonlocal current, pending_heading
        text = "\n".join(current).strip()
        if text:
            paragraphs.append((pending_heading, text))
            pending_heading = ""
        current = []

    for line in lines:
        if re.match(r"^\s{0,3}(```|~~~)", line):
            flush()
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            flush()
            label = heading.group(1).strip()
            # Cabeçalhos genéricos são apenas contexto. Um cabeçalho que já
            # contém uma descrição completa continua como conteúdo analisável.
            if _is_context_heading(label) or len(_normalize(label).split()) <= 3:
                pending_heading = line.strip()
            else:
                current.append(line.strip())
            continue
        if not line.strip():
            flush()
        else:
            current.append(line)
    flush()
    return paragraphs


def _contextual_excerpt(heading: str, paragraph: str, sentence: str,
                        matched_terms: list[str], *, max_chars: int = 1200) -> str:
    """Preserva o cabeçalho e a sentença que sustenta a classificação.

    Um parágrafo inteiro pode conter sinais distintos (por exemplo, uma
    experiência negativa seguida de uma positiva). Guardar o parágrafo completo
    para ambas criaria evidências idênticas e faria uma delas desaparecer pela
    deduplicação. A sentença completa é a menor unidade contextual verificável;
    o cabeçalho Markdown relevante é preservado junto dela.
    """
    prefix = heading.strip()
    body = sentence.strip() or paragraph.strip()
    full = f"{prefix}\n{body}" if prefix else body
    if len(full) <= max_chars:
        return full

    # Procura a expressão que acionou a regra no corpo e mapeia seu intervalo
    # para o texto original, preservando acentos, hífens e pontuação.
    span = _find_phrase_span(body, matched_terms)
    if span is not None and prefix:
        span = (span[0] + len(prefix) + 1, span[1] + len(prefix) + 1)
    if span is None:
        sentence_span = _find_phrase_span(full, [body[:80]])
        span = sentence_span
    if span is None:
        # Não há um termo lexical no corpo (por exemplo, o sinal veio apenas
        # do cabeçalho). Preserva o início da sentença, nunca o cabeçalho isolado.
        return full[:max_chars].rstrip()

    start_match, end_match = span
    prefix_budget = min(len(prefix) + 1, max_chars // 3) if prefix else 0
    body_budget = max_chars - prefix_budget
    body_start = max(0, start_match - prefix_budget - max(0, (body_budget - (end_match - start_match)) // 2))
    body_end = min(len(full), body_start + max_chars)
    body_start = max(0, body_end - max_chars)
    if body_start > 0:
        next_space = full.find(" ", body_start)
        if next_space != -1 and next_space < start_match:
            body_start = next_space + 1
    if body_end < len(full):
        previous_space = full.rfind(" ", start_match, body_end)
        if previous_space > end_match:
            body_end = previous_space
    excerpt = full[body_start:body_end].strip()
    if _find_phrase_span(excerpt, matched_terms) is None and matched_terms:
        # Uma expressão que só aparece no heading pode não estar no corpo;
        # ainda assim o recorte deve preservar a sentença que foi analisada.
        if prefix and excerpt.startswith(prefix):
            return excerpt[:max_chars]
        return body[:max_chars]
    return excerpt[:max_chars]


def _infer_content_kind(document: dict, text: str) -> str:
    """Classifica a natureza do documento sem confundi-la com a dor relatada."""
    kind = (document.get("kind") or "unknown").strip().lower()
    provider = (document.get("provider") or "").strip().lower()
    visible = _strip_non_prose_markup(text)
    normalized = _normalize(visible)
    if kind == "question" or provider == "stackexchange":
        return "technical_implementation_question"
    if any(_contains_phrase(normalized, phrase) for phrase in (
        "user story", "acceptance criteria", "sprint", "epic", "implementation todo",
        "requirements", "subtasks", "must have", "definition of done", "spike",
        "qa automation",
    )):
        return "project_requirement"
    if any(_contains_phrase(normalized, phrase) for phrase in _PROMOTIONAL_PHRASES):
        return "promotional_content"
    title = _normalize(document.get("title") or "")
    if re.match(r"^(idea|suggestion|proposal)\b", title) or title.startswith("idea "):
        return "project_or_idea_description"
    # Issues de repositórios com vocabulário claro de implementação pertencem
    # a um projeto de software; isso não significa que sejam pedidos de clientes.
    scope = _infer_context_scope(document, text)
    if provider == "github_issues" and scope == "software_implementation":
        return "project_requirement"
    return "unknown"


def _problem_headings(heading: str) -> list[str]:
    label = re.sub(r"^\s{0,3}#{1,6}\s+", "", heading).strip()
    normalized = _normalize(label)
    if "pain point" in normalized or "ponto de dor" in normalized:
        return ["pain point"]
    return []

_NEGATION_WORDS = frozenset({
    "no", "not", "never", "without", "neither", "nor", "hardly", "rarely", "none",
    "nao", "nunca", "jamais", "sem", "nenhum", "nenhuma",
    "don t", "doesn t", "didn t", "isn t", "aren t", "wasn t", "weren t",
    "haven t", "hasn t", "hadn t", "can t", "couldn t", "wouldn t",
})

_NEGATED_PROBLEM_NOUNS = frozenset({
    "problem", "problems", "issue", "issues", "difficulty", "difficulties",
    "trouble", "pain", "friction", "frustration", "complaint", "complaints",
    "problema", "problemas", "dificuldade", "dificuldades", "dor", "atrito",
    "reclamacao", "reclamacoes",
})


def _phrase_spans_normalized(normalized: str, phrase: str) -> list[tuple[int, int]]:
    """Devolve todas as ocorrências para não esconder uma menção positiva posterior."""
    normalized_phrase = _normalize(phrase)
    if not normalized_phrase:
        return []
    pattern = r"(?<!\w)" + r"\s+".join(
        re.escape(part) for part in normalized_phrase.split()
    ) + r"(?!\w)"
    return [match.span() for match in re.finditer(pattern, normalized)]


def _has_negation_before(normalized: str, start: int) -> bool:
    """Detecta negação local anterior ao gatilho dentro da mesma oração.

    Limita a janela à oração mais recente e ignora conectores adversativos,
    evitando que "não temos problema, mas..." negue também o que vem depois.
    """
    prefix = normalized[:start].strip()
    if not prefix:
        return False
    # Uma conjunção adversativa inicia uma nova proposição: a negação anterior
    # não deve neutralizar um relato positivo/negativo que venha depois dela.
    prefix = re.split(
        r"\b(?:but|however|although|though|yet|except|mas|porem|contudo|"
        r"entretanto|todavia)\b|[,;:!?]",
        prefix,
    )[-1].strip()
    if not prefix:
        return False
    words = prefix.split()
    tail = words[-8:]
    tail_set = set(tail)

    # "não temos problema com processo manual", "we don't have an issue..."
    if any(word in _NEGATION_WORDS for word in tail_set) and any(
        word in _NEGATED_PROBLEM_NOUNS for word in tail
    ):
        return True

    # Negação imediatamente antes do predicado: "not time-consuming",
    # "não é demorado", "sem dificuldade".
    direct = re.compile(
        r"(?:^|\s)(?:no|not|never|without|neither|nor|hardly|rarely|none|"
        r"nao|nunca|jamais|sem|don t|doesn t|didn t|isn t|aren t|wasn t|weren t|"
        r"haven t|hasn t|hadn t|can t|couldn t|wouldn t)"
        r"(?:\s+(?:really|actually|very|so|particularly|at|all|a|an|the|any|much|"
        r"muito|mesmo|de|todo|toda|e|esta|estava|parece|fica|foi))?\s*$"
    )
    if direct.search(prefix):
        # "not only" e "not just" não negam o predicado seguinte.
        if re.search(r"(?:^|\s)not\s+(?:only|just)\s*$", prefix):
            return False
        return True

    # Verbos de posse/experiência próximos de substantivos de problema.
    if re.search(
        r"(?:^|\s)(?:nao|nunca|jamais)\s+"
        r"(?:tenho|temos|tem|tive|tivemos|tinha|tinham|possuo|possui|"
        r"enfrento|enfrentamos|experimento|experimentamos)\s*$", prefix,
    ):
        return True
    if re.search(
        r"(?:^|\s)(?:do not|does not|did not|don t|doesn t|didn t)\s+"
        r"(?:have|experience|encounter)\s*$", prefix,
    ):
        return True
    return False


def _has_negation_after(normalized: str, end: int, evidence_type: str) -> bool:
    """Reconhece negação explícita do conceito descrito pelo gatilho anterior."""
    if evidence_type != "problem_report":
        return False
    suffix = normalized[end:].strip()
    if not suffix:
        return False
    patterns = (
        # "the manual process is not a problem / difficult / time-consuming"
        r"^(?:is|are|was|were|seems|seem|feels|feel)\s+(?:not|never)\s+"
        r"(?:(?:really|very|particularly|at all)\s+)*(?:a\s+)?"
        r"(?:problem|issue|difficulty|difficult|hard|pain|challenge|time consuming)\b",
        # "o processo manual não é um problema/difícil/demorado"
        r"^(?:nao|nunca|jamais)\s+(?:(?:e|esta|estava|parece|fica|foi)\s+)?"
        r"(?:(?:um|uma|muito|realmente)\s+)*(?:problema|dificuldade|dificil|duro|dor|desafio|demorado)\b",
        # "o processo não consome tempo / não toma muito tempo"
        r"^(?:does not|doesn t|do not|don t|is not|isn t)\s+"
        r"(?:take|takes|consume|consumes|require|requires)\s+(?:much\s+)?time\b",
        r"^(?:nao|nunca)\s+(?:consome|toma|leva|demora)\s+(?:muito\s+)?tempo\b",
    )
    return any(re.search(pattern, suffix) for pattern in patterns)


def _is_negated_match(sentence: str, phrase: str, evidence_type: str) -> bool:
    normalized = _normalize(sentence)
    spans = _phrase_spans_normalized(normalized, phrase)
    if not spans:
        return False
    # Se a expressão aparece tanto em uma oração negada quanto em outra
    # afirmativa, a ocorrência afirmativa mantém o sinal lexical.
    return all(
        _has_negation_before(normalized, start)
        or _has_negation_after(normalized, end, evidence_type)
        for start, end in spans
    )

def _matching_categories(sentence: str) -> list[dict]:
    normalized = _normalize(sentence)
    matches = []
    for evidence_type, phrases in _RULES.items():
        found = [
            phrase for phrase in phrases
            if _contains_phrase(normalized, phrase)
            and not _is_negated_match(sentence, phrase, evidence_type)
        ]
        if found:
            # Regras com expressões específicas e mais de um sinal têm maior
            # força heurística; não interpretar como probabilidade.
            specificity = sum(1 for phrase in found if len(phrase.split()) > 1)
            strength = min(0.85, 0.55 + 0.08 * (len(found) - 1) + 0.07 * bool(specificity))
            matches.append({
                "evidence_type": evidence_type,
                "matched_terms": found,
                "strength": strength,
                "priority": _PRIORITY[evidence_type],
            })
    return sorted(matches, key=lambda item: (-item["strength"], item["priority"]))


def _infer_theme(text: str) -> str:
    normalized = _normalize(text)
    for theme, phrases in _THEME_RULES.items():
        if any(_contains_phrase(normalized, phrase) for phrase in phrases):
            return theme
    return "general"


def _date_only(value):
    if not isinstance(value, str) or len(value) < 10:
        return None
    candidate = value[:10]
    try:
        return datetime.strptime(candidate, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def _document_candidates(document: dict) -> list[dict]:
    title = (document.get("title") or "").strip()
    body = (document.get("text") or "").strip()
    kind = (document.get("kind") or "unknown").strip().lower()
    full_text = title + "\n" + body
    content_kind = _infer_content_kind(document, full_text)
    context_scope = _infer_context_scope(document, full_text, content_kind)

    segments: list[tuple[str, str, str, str, bool]] = []
    if title:
        segments.append(("", title, title, "title", False))
    for heading, paragraph in _markdown_paragraphs(body):
        for sentence_index, sentence in enumerate(_split_sentences(paragraph)):
            segments.append((heading, paragraph, sentence, "text", sentence_index == 0))

    best_by_type = {}
    for heading, paragraph, sentence, field, heading_can_classify in segments:
        if not sentence.strip():
            continue
        visible_sentence = _strip_non_prose_markup(sentence)
        if not visible_sentence or _is_non_actionable_template_prompt(visible_sentence):
            continue
        categories = _matching_categories(visible_sentence)
        heading_terms = _problem_headings(heading) if heading_can_classify else []
        if heading_terms and len(_normalize(visible_sentence).split()) >= 4:
            categories.extend(_matching_categories(" ".join(heading_terms)))

        # Uma expressão como "takes too much time" só é experiência negativa
        # quando o autor sinaliza vivência própria. Descrições genéricas de
        # projetos podem ser registradas como problema hipotético/contextual,
        # mas não como experiência vivida.
        subjective_experience = any(_contains_phrase(_normalize(visible_sentence), phrase) for phrase in (
            "frustrating", "frustrated", "waste of time", "wasting time", "frustrante",
            "frustrado", "perdi tempo",
        ))
        firsthand_context = (
            _has_firsthand_marker(visible_sentence)
            or _has_firsthand_marker(_strip_non_prose_markup(paragraph))
            or subjective_experience
        )
        if not firsthand_context:
            categories = [item for item in categories
                          if item["evidence_type"] != "negative_experience"]
        if not categories:
            continue

        categories = sorted(
            categories,
            key=lambda item: (-item["strength"], item["priority"]),
        )
        selected = categories[0]
        evidence_type = selected["evidence_type"]
        excerpt = _contextual_excerpt(heading, paragraph, sentence, selected["matched_terms"])
        # O termo acionador precisa aparecer em prosa visível no próprio trecho
        # salvo. Isso impede que links removidos do texto classificável gerem
        # uma evidência sem sustentação textual.
        visible_excerpt = _normalize(_strip_non_prose_markup(excerpt))
        matched_terms = [term for term in selected["matched_terms"]
                         if _contains_phrase(visible_excerpt, term)]
        if not matched_terms:
            continue
        if field == "text" and len(_normalize(visible_sentence).split()) < 4:
            continue

        candidate_scope = _infer_context_scope(document, excerpt, content_kind)
        candidate = {
            "excerpt": excerpt,
            "evidence_type": evidence_type,
            "matched_terms": matched_terms,
            "confidence": max(0.4, selected["strength"] - (0.05 if field == "title" else 0.0)),
            "excerpt_field": field,
            "kind": kind,
            "content_kind": content_kind,
            "context_scope": candidate_scope,
            "theme": _infer_theme(_strip_non_prose_markup(excerpt)),
        }
        previous = best_by_type.get(evidence_type)
        if previous is None or candidate["confidence"] > previous["confidence"]:
            best_by_type[evidence_type] = candidate

    candidates = sorted(
        best_by_type.values(),
        key=lambda item: (-item["confidence"], _PRIORITY[item["evidence_type"]], item["excerpt"]),
    )
    unique: list[dict] = []
    seen_quotes: set[str] = set()
    for candidate in candidates:
        quote_key = " ".join(candidate["excerpt"].split()).casefold()
        if quote_key in seen_quotes:
            continue
        seen_quotes.add(quote_key)
        unique.append(candidate)
        if len(unique) >= MAX_EVIDENCE_PER_DOCUMENT:
            break
    return unique


def classify_document(document: dict) -> list[dict]:
    """Devolve até três evidências candidatas extraídas de um documento."""
    if not isinstance(document, dict):
        raise AnalyzerError("Documento precisa ser um objeto.")
    return _document_candidates(document)


class AnalyzerError(ValueError):
    """Erro de análise ou configuração do analisador."""


def _load_documents(conn, investigation_id: int):
    return conn.execute(
        """SELECT d.id, d.current_version_id, d.provider, d.external_id, d.kind, d.url, d.target_url,
                  d.title, d.text, d.author, d.published_at, d.language,
                  d.country_context, s.name AS source_name,
                  GROUP_CONCAT(DISTINCT t.facet_id) AS facet_ids
           FROM search_document d
           JOIN search_hit h ON h.document_id=d.id
           JOIN search_run r ON r.id=h.run_id
           LEFT JOIN orchestration_task t ON t.id=r.orchestration_task_id
           LEFT JOIN research_source s ON s.id=d.source_id
           WHERE r.investigation_id=?
           GROUP BY d.id
           ORDER BY COALESCE(d.published_at, '') DESC, d.id DESC""",
        (investigation_id,),
    ).fetchall()


def _within_period(published_at: str | None, since: str | None, until: str | None,
                   date_mode: str) -> tuple[bool, str | None]:
    published = _date_only(published_at)
    has_window = bool(since or until)
    if has_window and published is None:
        if date_mode == "strict":
            return False, "data de publicação desconhecida"
        return True, "data de publicação desconhecida; preservado pelo modo priority"
    if published is not None and since and published < since:
        if date_mode == "strict":
            return False, "publicação anterior ao período"
        return True, "publicação anterior ao período; preservada como contexto histórico"
    if published is not None and until and published > until:
        if date_mode == "strict":
            return False, "publicação posterior ao período"
        return True, "publicação posterior ao período; preservada como contexto fora da janela"
    if date_mode == "strict":
        return True, None
    return True, None


def _limitations(document: dict, date_mode: str, temporal_note: str | None,
                 content_kind: str = "unknown", context_scope: str = "unknown") -> str:
    notes = [
        "Classificação lexical determinística; requer revisão humana.",
        "A força heurística não é probabilidade estatística nem mede prevalência ou disposição a pagar.",
    ]
    provider = document.get("provider")
    if provider == "hn_algolia":
        notes.append("Discussão do Hacker News não representa uma amostra do mercado brasileiro.")
    elif provider == "manual_import":
        notes.append("Texto importado manualmente pelo usuário; origem e transcrição não foram verificadas automaticamente.")
    else:
        notes.append("A representatividade da fonte e a integridade do conteúdo exigem revisão humana.")
    if content_kind == "technical_implementation_question":
        notes.append("Pergunta técnica de implementação; não equivale, por si só, a relato de comprador ou dor empresarial.")
    elif content_kind == "project_requirement":
        notes.append("Requisito de projeto/software; não comprova que um cliente real tenha relatado a dor.")
    elif content_kind == "project_or_idea_description":
        notes.append("Descrição de ideia/projeto; não comprova uso, demanda independente ou disposição a pagar.")
    elif content_kind == "promotional_content":
        notes.append("Conteúdo promocional; não deve ser contado como confirmação independente de demanda.")
    if context_scope == "software_implementation":
        notes.append("Escopo de implementação de software; não demonstra, por si só, uma dor de comprador ou usuário final.")
    elif context_scope == "project_process":
        notes.append("Escopo de processo interno de projeto/equipe; a aderência ao público-alvo comercial não foi demonstrada.")
    elif context_scope == "business_workflow":
        notes.append("Escopo de fluxo de trabalho empresarial; ainda não comprova que o autor seja comprador ou pertença ao público-alvo.")
    if not _date_only(document.get("published_at")):
        notes.append("Data de publicação desconhecida.")
    if date_mode == "priority" and temporal_note:
        notes.append(temporal_note + ".")
    return " ".join(notes)


def analyze_investigation(conn, investigation_id: int, *, limit_documents: int = 500,
                          now: str | None = None) -> dict:
    """Classifica documentos de uma investigação e registra evidências candidatas.

    A operação é idempotente por (documento, investigação, trecho). Evidências
    existentes, inclusive revisões manuais, nunca são sobrescritas.
    """
    if isinstance(investigation_id, bool) or not isinstance(investigation_id, int) or investigation_id <= 0:
        raise AnalyzerError("ID de investigação inválido.")
    if isinstance(limit_documents, bool) or not isinstance(limit_documents, int) or not 1 <= limit_documents <= 10000:
        raise AnalyzerError("--limit-documents deve estar entre 1 e 10000.")

    investigation = conn.execute(
        "SELECT id, name, since_date, until_date, date_mode FROM investigation WHERE id=?",
        (investigation_id,),
    ).fetchone()
    if investigation is None:
        raise AnalyzerError(f"Investigação não encontrada: #{investigation_id}.")

    docs = _load_documents(conn, investigation_id)
    eligible = []
    excluded = 0
    for row in docs:
        doc = dict(row)
        accepted, _ = _within_period(
            doc.get("published_at"), investigation["since_date"],
            investigation["until_date"], investigation["date_mode"],
        )
        if accepted:
            eligible.append(doc)
        else:
            excluded += 1
    selected = eligible[:limit_documents]
    stamp = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with transaction(conn):
        cur = conn.execute(
            """INSERT INTO analysis_run
               (investigation_id, classifier_name, classifier_version, status,
                started_at, documents_found, documents_excluded_temporal)
               VALUES (?, ?, ?, 'running', ?, ?, ?)""",
            (investigation_id, CLASSIFIER_NAME, CLASSIFIER_VERSION, stamp, len(docs), excluded),
        )
        analysis_run_id = cur.lastrowid

    examined = without_candidate = created = existing = 0
    try:
        for document in selected:
            examined += 1
            candidates = classify_document(document)
            previous_auto = conn.execute(
                """SELECT id FROM evidence WHERE investigation_id=? AND document_id=?
                   AND classifier_name=?""",
                (investigation_id, document["id"], CLASSIFIER_NAME),
            ).fetchall()
            if not candidates:
                without_candidate += 1
                for previous in previous_auto:
                    knowledge_store.marcar_classificacao_obsoleta(
                        conn, previous["id"], classifier_name=CLASSIFIER_NAME,
                        current_version=CLASSIFIER_VERSION,
                    )
                continue
            facet_ids = document.get("facet_ids") or ""
            themes = [item for item in facet_ids.split(",") if item]
            # O tema é inferido no trecho candidato, não no documento inteiro:
            # evita que uma seção financeira contamine uma evidência de outro assunto.
            theme = "general"
            if document.get("provider") == "hn_algolia":
                context_parts = [f"Hacker News: {document.get('kind') or 'tipo desconhecido'}"]
            elif document.get("provider") == "manual_import":
                context_parts = ["Texto importado manualmente pelo usuário"]
            else:
                context_parts = [f"Provedor de origem: {document.get('provider') or 'desconhecido'}"]
            if document.get("author"):
                context_parts.append(f"autor público: {document['author']}")
            if themes:
                context_parts.append("facetas de origem: " + ", ".join(themes))
            context = "; ".join(context_parts)
            _, temporal_note = _within_period(
                document.get("published_at"), investigation["since_date"],
                investigation["until_date"], investigation["date_mode"],
            )
            current_evidence_ids = set()

            for candidate in candidates:
                limitations = _limitations(
                    document, investigation["date_mode"], temporal_note,
                    candidate.get("content_kind", "unknown"),
                    candidate.get("context_scope", "unknown"),
                )
                quote = candidate["excerpt"]
                found = knowledge_store.obter_evidencia_por_trecho(
                    conn, investigation_id=investigation_id,
                    document_id=document["id"], excerpt=quote,
                )
                if found is not None:
                    existing += 1
                    current_evidence_ids.add(found["id"])
                    knowledge_store.atualizar_classificacao_evidencia(
                        conn, found["id"], evidence_type=candidate["evidence_type"],
                        content_kind=candidate.get("content_kind", "unknown"),
                        context_scope=candidate.get("context_scope", "unknown"),
                        theme=candidate.get("theme") or theme, limitations=limitations,
                        classification_confidence=candidate["confidence"],
                        classifier_name=CLASSIFIER_NAME, classifier_version=CLASSIFIER_VERSION,
                        classification_method="deterministic_lexical_rules",
                        matched_terms=candidate["matched_terms"],
                    )
                    continue
                evidence_id = knowledge_store.criar_evidencia(
                    conn,
                    investigation_id=investigation_id,
                    document_id=document["id"],
                    excerpt=quote,
                    evidence_type=candidate["evidence_type"],
                    content_kind=candidate.get("content_kind", "unknown"),
                    context_scope=candidate.get("context_scope", "unknown"),
                    theme=candidate.get("theme") or theme,
                    associated_date=_date_only(document.get("published_at")),
                    context=context + f"; trecho extraído de {candidate['excerpt_field']}",
                    limitations=limitations,
                    classification_confidence=candidate["confidence"],
                    review_status="needs_review",
                    analysis_run_id=analysis_run_id,
                    classifier_name=CLASSIFIER_NAME,
                    classifier_version=CLASSIFIER_VERSION,
                    classification_method="deterministic_lexical_rules",
                    matched_terms=candidate["matched_terms"],
                    source_version_id=document.get("current_version_id"),
                )
                current_evidence_ids.add(evidence_id)
                created += 1

            # Candidatos automáticos de versões anteriores que não aparecem
            # mais na análise atual ficam marcados como históricos, sem rejeição
            # automática e sem alterar o estado de revisão humana.
            for previous in previous_auto:
                if previous["id"] not in current_evidence_ids:
                    knowledge_store.marcar_classificacao_obsoleta(
                        conn, previous["id"], classifier_name=CLASSIFIER_NAME,
                        current_version=CLASSIFIER_VERSION,
                    )

        finished_stamp = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with transaction(conn):
            conn.execute(
                """UPDATE analysis_run SET status='completed', finished_at=?,
                   documents_examined=?, documents_without_candidate=?,
                   evidence_created=?, evidence_existing=? WHERE id=?""",
                (finished_stamp, examined, without_candidate, created, existing, analysis_run_id),
            )
    except Exception as exc:
        message = " ".join(str(exc).split())[:1200]
        finished_stamp = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with transaction(conn):
            conn.execute(
                "UPDATE analysis_run SET status='failed', finished_at=?, documents_examined=?, "
                "documents_without_candidate=?, evidence_created=?, evidence_existing=?, error=? WHERE id=?",
                (finished_stamp, examined, without_candidate, created, existing, message, analysis_run_id),
            )
        raise AnalyzerError(f"Análise #{analysis_run_id} falhou: {message}") from exc

    counts = Counter()
    for row in conn.execute(
        "SELECT evidence_type, COUNT(*) AS total FROM evidence WHERE analysis_run_id=? GROUP BY evidence_type",
        (analysis_run_id,),
    ):
        counts[row["evidence_type"]] = row["total"]
    return {
        "analysis_run_id": analysis_run_id,
        "investigation_id": investigation_id,
        "investigation_name": investigation["name"],
        "status": "completed",
        "documents_found": len(docs),
        "documents_eligible": len(eligible),
        "documents_examined": examined,
        "documents_excluded_temporal": excluded,
        "documents_truncated": max(0, len(eligible) - len(selected)),
        "documents_without_candidate": without_candidate,
        "evidence_created": created,
        "evidence_existing": existing,
        "evidence_by_type": dict(counts),
    }


def list_analysis_runs(conn, investigation_id: int, limit: int = 20):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise AnalyzerError("O limite precisa estar entre 1 e 100.")
    return conn.execute(
        "SELECT * FROM analysis_run WHERE investigation_id=? ORDER BY id DESC LIMIT ?",
        (investigation_id, limit),
    ).fetchall()


def list_investigation_evidence(conn, investigation_id: int, *, evidence_type=None,
                                review_status=None, limit: int = 50):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise AnalyzerError("O limite precisa estar entre 1 e 500.")
    sql = (
        "SELECT e.*, d.provider, d.external_id, d.kind, d.url, d.title, d.published_at, "
        "s.name AS source_name, v.current_version_id AS current_source_version_id, "
        "v.origin_version_hash, v.origin_content_hash, "
        "v.reviewed_version_hash, v.current_version_hash, v.source_version_status, "
        "v.review_version_status FROM evidence e "
        "JOIN search_document d ON d.id=e.document_id "
        "JOIN evidence_source_version_status v ON v.evidence_id=e.id "
        "LEFT JOIN research_source s ON s.id=d.source_id WHERE e.investigation_id=?"
    )
    params = [investigation_id]
    if evidence_type:
        if evidence_type not in knowledge_store.EVIDENCE_TYPES:
            raise AnalyzerError("Tipo de evidência inválido.")
        sql += " AND e.evidence_type=?"
        params.append(evidence_type)
    if review_status:
        if review_status not in knowledge_store.EVIDENCE_STATUSES:
            raise AnalyzerError("Estado de revisão inválido.")
        sql += " AND e.review_status=?"
        params.append(review_status)
    sql += " ORDER BY e.id DESC LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def get_evidence(conn, evidence_id: int):
    return conn.execute(
        """SELECT e.*, d.provider, d.external_id, d.kind, d.url, d.title,
                  d.published_at, s.name AS source_name,
                  v.current_version_id AS current_source_version_id,
                  v.origin_version_hash, v.origin_content_hash, v.reviewed_version_hash,
                  v.current_version_hash, v.source_version_status, v.review_version_status
           FROM evidence e JOIN search_document d ON d.id=e.document_id
           JOIN evidence_source_version_status v ON v.evidence_id=e.id
           LEFT JOIN research_source s ON s.id=d.source_id WHERE e.id=?""",
        (evidence_id,),
    ).fetchone()

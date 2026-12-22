"""Decomposição determinística de briefings em problemas pesquisáveis.

O catálogo é intencionalmente explícito: termos não reconhecidos permanecem como
termos originais e são marcados para revisão, em vez de receberem traduções ou
problemas inventados.
"""

from __future__ import annotations

import re
import unicodedata


PROVIDER_BUDGETS = {
    "hn_algolia": 30,
    "github_issues": 6,
    "stackexchange": 6,
}


def fold(value: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(char)
    )


def _normalized_terms(value: str) -> str:
    """Normaliza pontuação/separadores para detectar aliases em texto natural."""
    folded = fold(value)
    return " ".join(re.findall(r"[a-z0-9]+", folded))


def _contains_phrase(text: str, phrase: str) -> bool:
    haystack = f" {_normalized_terms(text)} "
    needle = f" {_normalized_terms(phrase)} "
    return needle in haystack


_FALLBACK_STOPWORDS = {
    "a", "as", "o", "os", "de", "da", "das", "do", "dos", "para", "por",
    "em", "no", "na", "nos", "nas", "com", "sem", "e", "ou", "um", "uma",
    "uns", "umas", "the", "for", "and", "or", "of", "in", "on", "with",
    "problem", "problems", "problema", "problemas", "desafio", "desafios",
    "operacional", "operacionais", "operations", "operational", "market",
    "mercado", "study", "pesquisa", "analise", "análise", "estudo",
    "brasileiro", "brasileira", "brasileiros", "brasileiras",
}

def fallback_language(brief: str) -> str:
    """Detecta apenas o idioma provável do texto original; não o traduz."""
    if re.search(r"[áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ]", brief):
        return "pt"
    tokens = {fold(token) for token in re.findall(r"[^\W_]+", brief, flags=re.UNICODE)}
    pt_markers = {
        "para", "pequenas", "empresas", "gestao", "estoque", "cobranca",
        "faturamento", "servicos", "nota", "fiscal", "boletos",
        "atendimento", "planilhas", "processos", "financeiro", "varejo",
    }
    en_markers = {
        "the", "for", "with", "small", "business", "invoice", "inventory",
        "billing", "cloud", "costs", "aws", "ec2", "orphaned", "unattached",
        "resource", "resources", "elastic", "volume", "volumes", "finops",
        "reverse", "logistics", "logistic", "developer", "developers",
        "development", "productivity", "code", "review", "automation",
        "field", "service", "management", "software", "tools", "saas",
        "startup", "startups", "workflow", "workflows", "pricing", "integration",
        "integrations", "issue", "issues", "api", "monitoring", "optimization",
    }
    pt_score = len(tokens & pt_markers)
    en_score = len(tokens & en_markers)
    return "en" if en_score > pt_score else "pt"

def fallback_query(brief: str) -> str:
    """Preserva palavras originais e remove apenas conectivos/termos genéricos."""
    tokens = re.findall(r"[^\W_]+", brief, flags=re.UNICODE)
    useful = [token for token in tokens if fold(token) not in _FALLBACK_STOPWORDS and len(token) > 1]
    query = " ".join(useful[:5]) or " ".join(tokens[:3])
    return query.strip()


# Cada cluster contém uma consulta curta que descreve uma fricção concreta,
# em vez de repetir somente o nome do público-alvo.
CLUSTERS = {
    "billing_finance": {
        "label": "Financeiro, cobrança e faturamento",
        "description": "Emissão, conciliação, recebíveis e atrasos de pagamento.",
        "market_search": {
            "pt_terms": (
                "nota fiscal", "processamento de faturas", "captura de dados de faturas",
                "contas a pagar", "contas a receber", "conciliação de pagamentos",
                "conciliação bancária", "OCR de faturas",
            ),
            "en_terms": (
                "invoice processing", "invoice data capture", "accounts payable automation",
                "accounts receivable", "payment reconciliation", "bank reconciliation",
                "invoice OCR", "supplier invoice processing",
            ),
            "workflow_pt": (
                "entrada de faturas de fornecedores", "extração de dados de notas fiscais",
                "conciliação de pagamentos", "processamento de contas a pagar",
            ),
            "workflow_en": (
                "supplier invoice processing", "invoice data extraction",
                "accounts payable workflow", "payment matching", "bank statement reconciliation",
            ),
            "anchors": {
                "invoice": ("invoice", "invoices", "fatura", "faturas", "nota fiscal", "notas fiscais", "bill processing"),
                "capture": ("invoice data capture", "invoice capture", "document capture", "ocr", "optical character recognition", "data extraction", "document extraction", "invoice scanning", "captura de dados", "extração de documentos"),
                "accounts_payable": ("accounts payable", "ap automation", "ap invoice", "supplier invoice", "vendor invoice", "purchase order", "three way matching", "contas a pagar", "faturas de fornecedores"),
                "reconciliation": ("payment reconciliation", "bank reconciliation", "transaction matching", "invoice matching", "conciliação de pagamentos", "conciliação bancária", "conciliação de transações"),
                "accounts_receivable": ("accounts receivable", "receivables", "customer invoicing", "invoice issuance", "contas a receber", "cobrança de clientes"),
            },
        },
        "aliases": (
            "cobranca", "faturamento", "financeiro", "financeira", "financeiros", "financeiras", "fluxo de caixa",
            "conciliacao", "contas a receber", "contas a pagar", "inadimplencia",
            "pagamento atrasado", "nota fiscal", "notas fiscais", "nfe", "nf e",
            "boletos", "invoice", "invoicing", "billing", "invoice processing",
            "invoice capture", "invoice data capture", "invoice scanning", "ocr de faturas",
            "captura de dados de faturas", "accounts payable automation",
            "accounts receivable", "late payment", "payment reconciliation",
        ),
        "queries": {
            "hn_algolia": {"query": "invoice payment", "language": "en", "tags": "both"},
            "github_issues": {"query": "invoice reconciliation", "language": "en", "sort": "best"},
            "stackexchange": {
                "query": "nota fiscal", "language": "pt",
                "site": "pt.stackoverflow", "sort": "relevance",
            },
        },
        "followups": {
            "hn_algolia": {"query": "late invoice payment", "language": "en", "tags": "both"},
            "github_issues": {"query": "late invoice payment", "language": "en", "sort": "comments"},
            "stackexchange": {
                "query": "boleto pagamento", "language": "pt",
                "site": "pt.stackoverflow", "sort": "votes",
            },
        },
        "question": "Quais falhas ou atritos aparecem em cobrança, faturamento e recebíveis?",
        "purpose": "Localizar problemas de fluxo financeiro; relatos técnicos não provam inadimplência ou disposição a pagar no mercado.",
    },
    "inventory_orders": {
        "label": "Estoque, pedidos e operação",
        "description": "Controle de estoque, sincronização, pedidos e divergências.",
        "market_search": {
            "pt_terms": (
                "controle de estoque", "gestão de inventário", "sincronização de estoque",
                "gestão de pedidos", "processamento de pedidos", "reposição de estoque",
            ),
            "en_terms": (
                "inventory management", "inventory tracking", "stock synchronization",
                "order management", "order fulfillment", "warehouse management",
                "demand forecasting", "reorder automation",
            ),
            "workflow_pt": (
                "atualização de saldo de estoque", "sincronização de pedidos e estoque",
                "separação e envio de pedidos", "previsão e reposição de estoque",
            ),
            "workflow_en": (
                "inventory synchronization", "order fulfillment workflow",
                "warehouse inventory tracking", "demand planning", "automated replenishment",
            ),
            "anchors": {
                "inventory_management": ("inventory management", "inventory tracking", "stock management", "stock control", "controle de estoque", "gestão de estoque", "gestão de inventário"),
                "order_fulfillment": ("order management", "order fulfillment", "order processing", "pedido fulfillment", "gestão de pedidos", "processamento de pedidos"),
                "warehouse": ("warehouse management", "warehouse inventory", "warehouse operations", "wms", "armazém", "armazenagem"),
                "replenishment": ("demand forecasting", "reorder point", "automated replenishment", "reposição automática", "previsão de demanda"),
                "synchronization": ("stock synchronization", "inventory synchronization", "real time inventory", "sincronização de estoque"),
            },
        },
        "aliases": (
            "estoque", "estoques", "inventario", "inventarios", "controle de estoque",
            "gestao de estoque", "gestao de estoques",
            "inventory", "stock management", "stock synchronization",
            "order management", "order fulfillment",
        ),
        "queries": {
            "hn_algolia": {"query": "inventory management", "language": "en", "tags": "both"},
            "github_issues": {"query": "inventory management", "language": "en", "sort": "best"},
            "stackexchange": {
                "query": "controle de estoque", "language": "pt",
                "site": "pt.stackoverflow", "sort": "relevance",
            },
        },
        "followups": {
            "hn_algolia": {"query": "inventory synchronization", "language": "en", "tags": "both"},
            "github_issues": {"query": "stock synchronization", "language": "en", "sort": "comments"},
            "stackexchange": {
                "query": "estoque sincronizacao", "language": "pt",
                "site": "pt.stackoverflow", "sort": "votes",
            },
        },
        "question": "Que dificuldades aparecem no controle de estoque e no fluxo de pedidos?",
        "purpose": "Encontrar falhas de sincronização e controle operacional; não inferir prevalência a partir de questões técnicas.",
    },
    "customer_channels": {
        "label": "Atendimento e canais com clientes",
        "description": "WhatsApp, integrações de atendimento e automação de suporte.",
        "market_search": {
            "pt_terms": (
                "software de atendimento ao cliente", "helpdesk", "central de atendimento",
                "integração WhatsApp Business", "atendimento omnichannel",
                "automação de suporte", "agendamento online",
            ),
            "en_terms": (
                "customer support software", "helpdesk software", "contact center",
                "omnichannel support", "WhatsApp Business integration",
                "messaging automation", "appointment scheduling",
            ),
            "workflow_pt": (
                "gestão de tickets de atendimento", "integração de mensagens com CRM",
                "automação de respostas e suporte", "agendamento e lembretes para clientes",
            ),
            "workflow_en": (
                "customer ticket management", "CRM messaging integration",
                "support workflow automation", "appointment booking and reminders",
            ),
            "anchors": {
                "customer_support": ("customer support", "customer service", "helpdesk", "service desk", "ticketing system", "atendimento ao cliente", "suporte ao cliente", "central de atendimento"),
                "messaging": ("whatsapp business", "whatsapp api", "business messaging", "messaging automation", "chat automation", "integração whatsapp", "mensageria"),
                "omnichannel": ("omnichannel", "multi channel support", "contact center", "unified inbox", "atendimento omnichannel"),
                "scheduling": ("appointment scheduling", "online booking", "appointment reminders", "agendamento online", "lembretes de agendamento"),
            },
        },
        "aliases": (
            "whatsapp", "whatsapp business", "meta cloud api", "atendimento", "atendimentos",
            "suporte ao cliente", "atendimento ao cliente", "customer service",
            "customer support", "helpdesk", "agendamento", "appointment scheduling",
        ),
        "queries": {
            "hn_algolia": {"query": "WhatsApp customer support", "language": "en", "tags": "both"},
            "github_issues": {"query": "WhatsApp API webhook", "language": "en", "sort": "best"},
            "stackexchange": {
                "query": "WhatsApp API", "language": "pt",
                "site": "pt.stackoverflow", "sort": "relevance",
            },
        },
        "followups": {
            "hn_algolia": {"query": "customer support automation", "language": "en", "tags": "both"},
            "github_issues": {"query": "WhatsApp Cloud API template", "language": "en", "sort": "comments"},
            "stackexchange": {
                "query": "WhatsApp Cloud API", "language": "pt",
                "site": "pt.stackoverflow", "sort": "votes",
            },
        },
        "question": "Que dificuldades técnicas e operacionais surgem no atendimento e nos canais digitais?",
        "purpose": "Encontrar atritos de integração e atendimento; perguntas de desenvolvedores não equivalem a reclamações de compradores.",
    },
    "manual_workflows": {
        "label": "Planilhas e processos manuais",
        "description": "Digitação repetitiva, retrabalho, planilhas e integrações entre sistemas.",
        "market_search": {
            "pt_terms": (
                "automação de processos", "automação de planilhas", "entrada manual de dados",
                "captura de documentos", "extração de dados", "processamento de formulários",
                "automação administrativa",
            ),
            "en_terms": (
                "workflow automation", "manual data entry automation", "document processing",
                "document capture", "data extraction", "spreadsheet automation",
                "business process automation", "robotic process automation",
            ),
            "workflow_pt": (
                "digitalização de documentos", "extração automática de dados de documentos",
                "automação de tarefas repetitivas", "integração entre planilhas e sistemas",
            ),
            "workflow_en": (
                "document data extraction", "automated form processing",
                "repetitive task automation", "spreadsheet to system integration",
            ),
            "anchors": {
                "data_entry": ("manual data entry", "data entry automation", "data capture", "form processing", "entrada manual de dados", "digitação de dados", "captura de dados"),
                "document_automation": ("document processing", "document capture", "document automation", "document extraction", "ocr", "processamento de documentos", "extração de documentos"),
                "workflow_automation": ("workflow automation", "business process automation", "robotic process automation", "rpa", "automação de processos", "automação de fluxo de trabalho"),
                "spreadsheet_automation": ("spreadsheet automation", "spreadsheet integration", "excel automation", "automação de planilhas", "integração de planilhas"),
            },
        },
        "aliases": (
            "planilha", "planilhas", "trabalho manual", "processo manual",
            "processos manuais", "retrabalho", "digitacao manual", "entrada manual de dados",
            "tarefas repetitivas", "manual data entry", "spreadsheet automation",
        ),
        "queries": {
            "hn_algolia": {"query": "spreadsheet automation", "language": "en", "tags": "both"},
            "github_issues": {"query": "manual data entry automation", "language": "en", "sort": "best"},
            "stackexchange": {
                "query": "automacao planilhas", "language": "pt",
                "site": "pt.stackoverflow", "sort": "relevance",
            },
        },
        "followups": {
            "hn_algolia": {"query": "manual workflow automation", "language": "en", "tags": "both"},
            "github_issues": {"query": "spreadsheet workflow automation", "language": "en", "sort": "comments"},
            "stackexchange": {
                "query": "importar planilha", "language": "pt",
                "site": "pt.stackoverflow", "sort": "votes",
            },
        },
        "question": "Que tarefas repetitivas ainda dependem de planilhas ou entrada manual?",
        "purpose": "Buscar automação de trabalho repetitivo e integrações; presença de uma planilha não prova dor relevante.",
    },
    "cloud_resource_hygiene": {
        "label": "Recursos de nuvem abandonados",
        "description": "Volumes, endereços IP e recursos de nuvem sem uso ou vínculo.",
        "market_search": {
            "pt_terms": (
                "limpeza de recursos AWS", "recursos em nuvem sem uso",
                "volumes EBS desconectados", "endereços IP elásticos não utilizados",
                "otimização de custos cloud", "governança de recursos em nuvem",
            ),
            "en_terms": (
                "cloud resource cleanup", "orphaned cloud resources", "unattached EBS volumes",
                "unused Elastic IP", "cloud cost optimization", "cloud governance",
                "FinOps", "resource lifecycle management",
            ),
            "workflow_pt": (
                "identificação e limpeza de recursos abandonados",
                "inventário de ativos cloud", "otimização de custos de infraestrutura",
            ),
            "workflow_en": (
                "orphaned resource detection", "cloud asset inventory",
                "unused resource cleanup", "cloud cost governance",
            ),
            "anchors": {
                "orphaned_resources": ("orphaned resources", "orphaned ebs", "unattached ebs", "unused elastic ip", "unused cloud resources", "unattached volumes", "recursos abandonados", "volumes desconectados"),
                "cloud_cost_optimization": ("cloud cost optimization", "cloud waste", "finops", "aws cost management", "cloud cost management", "otimização de custos cloud", "desperdício em nuvem"),
                "cloud_governance": ("cloud governance", "resource lifecycle management", "cloud asset inventory", "resource cleanup", "governança de recursos", "inventário de ativos cloud"),
            },
        },
        "aliases": (
            "orphaned ebs", "unattached ebs", "unused elastic ip", "elastic ip",
            "aws orphaned", "orphaned resources", "orphaned cloud resources",
            "unused cloud resources", "unused aws resources", "cloud waste",
            "recursos aws abandonados", "recursos em nuvem sem uso", "volumes ebs",
        ),
        "queries": {
            "hn_algolia": {"query": "orphaned EBS", "language": "en", "tags": "both"},
            "github_issues": {"query": "unattached EBS volume", "language": "en", "sort": "best"},
            "stackexchange": {
                "query": "unattached EBS", "language": "en",
                "site": "serverfault", "sort": "relevance",
            },
        },
        "followups": {
            "hn_algolia": {"query": "unused AWS resources", "language": "en", "tags": "both"},
            "github_issues": {"query": "unused Elastic IP", "language": "en", "sort": "comments"},
            "stackexchange": {
                "query": "unused Elastic IP", "language": "en",
                "site": "serverfault", "sort": "votes",
            },
        },
        "question": "Que falhas, custos ou riscos surgem ao identificar e limpar recursos de nuvem sem uso?",
        "purpose": "Investigar gestão de recursos cloud; relatos técnicos não quantificam desperdício nem comprovam orçamento.",
    },
}

SMB_AUDIENCE_ALIASES = (
    "pequena empresa", "pequenas empresas", "pequeno negocio", "pequenos negocios",
    "microempresa", "microempresas", "pme", "pmes", "small business", "small businesses",
    "small company", "small companies", "freelancer", "freelancers", "prestador de servicos",
    "prestadores de servicos", "service provider", "service providers",
)
SMB_GENERIC_ALIASES = (
    "problemas operacionais", "problema operacional", "operacoes", "operations",
    "processos operacionais", "desafios operacionais", "gestao de pequenos negocios",
)


def decompose_brief(brief: str) -> dict:
    """Retorna perfil/cluster curado ou fallback explícito, sem inferência livre."""
    matched = [
        cluster_id for cluster_id, cluster in CLUSTERS.items()
        if any(_contains_phrase(brief, alias) for alias in cluster["aliases"])
    ]
    has_smb_audience = any(_contains_phrase(brief, alias) for alias in SMB_AUDIENCE_ALIASES)
    if matched:
        return {
            "profile_id": "problem_specific",
            "profile_label": (
                "Problema específico para pequenas empresas" if has_smb_audience else "Problema específico"
            ),
            "method": "curated_alias_match",
            "confidence_label": "regra explícita; revisar a interpretação do briefing",
            "problem_clusters": matched,
            "audience_detected": has_smb_audience,
        }
    if has_smb_audience or any(_contains_phrase(brief, alias) for alias in SMB_GENERIC_ALIASES):
        return {
            "profile_id": "small_business_operations",
            "profile_label": "Operações de pequenas empresas",
            "method": "curated_general_operations_profile",
            "confidence_label": "perfil amplo; clusters são hipóteses de pesquisa",
            "problem_clusters": [
                "billing_finance", "inventory_orders", "customer_channels", "manual_workflows",
            ],
            "audience_detected": has_smb_audience,
        }
    return {
        "profile_id": "unmapped_topic",
        "profile_label": "Tema sem decomposição curada",
        "method": "original_terms_fallback",
        "confidence_label": "não classificado; revisão humana necessária",
        "problem_clusters": ["unmapped_topic"],
        "audience_detected": False,
    }


def cluster_definition(cluster_id: str) -> dict:
    if cluster_id == "unmapped_topic":
        return {
            "label": "Tema não classificado",
            "description": "Mantém os termos do briefing sem inventar uma categoria ou tradução.",
        }
    return CLUSTERS[cluster_id]


def benchmark_cases() -> list[dict]:
    """Carrega casos de regressão versionados junto ao código."""
    import json
    from pathlib import Path

    path = Path(__file__).with_name("quality_cases.json")
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, list) or not payload:
        raise ValueError("O arquivo de casos de qualidade precisa conter uma lista não vazia.")
    seen_ids = set()
    required = {"id", "brief", "sources", "expected_profile", "expected_clusters", "expected_quality_status"}
    for index, case in enumerate(payload, start=1):
        if not isinstance(case, dict) or not required.issubset(case):
            raise ValueError(f"Caso de qualidade {index} não contém os campos obrigatórios.")
        if not all(isinstance(case[field], str) and case[field].strip()
                   for field in ("id", "brief", "expected_profile")):
            raise ValueError(f"Caso de qualidade {index} contém identificadores/textos inválidos.")
        if case["id"] in seen_ids:
            raise ValueError(f"ID de caso de qualidade duplicado: {case['id']}.")
        seen_ids.add(case["id"])
        if (not isinstance(case["sources"], list) or not case["sources"]
                or not all(source in {"hn_algolia", "github_issues", "stackexchange"}
                           for source in case["sources"])):
            raise ValueError(f"Caso de qualidade {case['id']} contém fontes inválidas.")
        if (not isinstance(case["expected_clusters"], list) or not case["expected_clusters"]
                or not all(isinstance(cluster, str) and cluster for cluster in case["expected_clusters"])):
            raise ValueError(f"Caso de qualidade {case['id']} contém clusters inválidos.")
        if case["expected_quality_status"] not in {"ready", "review"}:
            raise ValueError(f"Caso de qualidade {case['id']} contém status esperado inválido.")
    return payload

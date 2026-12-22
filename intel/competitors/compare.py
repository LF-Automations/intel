"""Matriz comparativa sem preencher lacunas com suposições."""

from intel.competitors import store

ATTRIBUTE_LABELS = {
    "target_audience": "Público-alvo",
    "value_proposition": "Proposta de valor",
    "feature": "Funcionalidades",
    "integration": "Integrações",
    "pricing_model": "Modelo de preço",
    "pricing": "Preço observado",
    "positioning": "Posicionamento",
    "distribution": "Distribuição",
    "security": "Segurança",
    "deployment": "Implantação",
    "support": "Suporte",
    "limitation": "Limitações",
    "other": "Outros dados",
}


def build_matrix(conn, investigation_id: int) -> dict:
    competitors = store.list_competitors(conn, investigation_id)
    matrix = {}
    documented = 0
    total_cells = len(competitors) * len(ATTRIBUTE_LABELS)
    for competitor in competitors:
        facts = store.list_facts(conn, investigation_id, competitor["competitor_id"])
        by_attribute = {attribute: [] for attribute in ATTRIBUTE_LABELS}
        for fact in facts:
            if fact["review_status"] == "rejected":
                continue
            evidence_ids = [item["evidence_id"] for item in fact["evidence"] if item["relation"] == "supports"]
            item = {
                "fact_id": fact["id"],
                "status": fact["review_status"],
                "value": fact["value"],
                "amount": fact["amount"],
                "currency": fact["currency"],
                "billing_period": fact["billing_period"],
                "confidence": fact["confidence"],
                "evidence_ids": evidence_ids,
            }
            by_attribute[fact["attribute"]].append(item)
        for attribute, values in by_attribute.items():
            if values:
                documented += 1
        matrix[competitor["competitor_id"]] = {
            "competitor": dict(competitor),
            "attributes": by_attribute,
        }
    return {
        "investigation_id": investigation_id,
        "attributes": ATTRIBUTE_LABELS,
        "competitors": matrix,
        "coverage": {
            "documented_cells": documented,
            "total_cells": total_cells,
            "ratio": (documented / total_cells) if total_cells else 0.0,
        },
        "limitations": [
            "Campo sem observação significa 'não documentado', não que o concorrente não ofereça o recurso.",
            "Fatos candidatos ainda não foram confirmados por revisão humana.",
            "Preços são observações datadas e podem mudar; compare moeda e período de cobrança.",
            "A matriz reflete apenas as fontes e evidências associadas a esta investigação.",
        ],
    }

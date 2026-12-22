import unittest

from intel.hn_search import SearchHit
from intel.search_quality import assess_search_quality


def make_hit(external_id, *, title="", text="", author="user"):
    return SearchHit(
        external_id=str(external_id),
        kind="issue",
        url=f"https://github.com/example/project/issues/{external_id}",
        target_url=None,
        title=title,
        text=text,
        author=author,
        published_at="2026-11-10T00:00:00Z",
        score=None,
    )


class TestSearchQuality(unittest.TestCase):
    def test_detecta_autores_automatizados_e_titulos_repetidos_sem_descartar(self):
        hits = [
            make_hit(
                index,
                title="[New] Brex — Account Executive, Small Business (Tier 2)",
                text="A public job record for a small business account executive.",
                author="github-actions[bot]",
            )
            for index in range(1, 10)
        ]
        result = assess_search_quality("small business", hits)
        self.assertEqual(result["status"], "review")
        self.assertEqual(result["automated_author_count"], 9)
        self.assertEqual(result["repeated_title_items"], 8)
        self.assertIn("automated_authors_present", result["warnings"])
        self.assertIn("repeated_titles_present", result["warnings"])
        self.assertEqual(result["discarded_hits"], 0)
        self.assertEqual(result["hit_count"], 9)

    def test_sinaliza_baixa_sobreposicao_lexical_sem_chamar_de_irrelevante(self):
        hits = [
            make_hit(i, title="Unrelated database migration", text="Schema changes", author=f"user{i}")
            for i in range(1, 6)
        ]
        result = assess_search_quality("WhatsApp API webhook", hits)
        self.assertEqual(result["low_query_overlap_count"], 5)
        self.assertIn("high_low_query_overlap", result["warnings"])
        self.assertIn("heurísticos", result["interpretation"])
        self.assertEqual(result["discarded_hits"], 0)

    def test_busca_sem_resultados_tem_amostra_insuficiente(self):
        result = assess_search_quality("invoice payment", [])
        self.assertEqual(result["status"], "insufficient_sample")
        self.assertIn("no_results_to_assess", result["warnings"])

    def test_resultados_sem_sinais_fortes_nao_sao_declarados_relevantes(self):
        hits = [
            make_hit(1, title="Invoice reconciliation failed", text="Payment records do not match.", author="ana"),
            make_hit(2, title="Inventory sync problem", text="Warehouse stock is not updated.", author="bruno"),
        ]
        result = assess_search_quality("invoice reconciliation", hits)
        self.assertEqual(result["status"], "no_obvious_noise")
        self.assertIn("revisão humana", result["interpretation"])
        self.assertEqual(result["discarded_hits"], 0)


if __name__ == "__main__":
    unittest.main()

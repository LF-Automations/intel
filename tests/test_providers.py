import unittest

from intel.providers import REGISTRY, WINDOWS, Limit, UnknownProvider, get_spec


class TestCatalogo(unittest.TestCase):
    def test_nenhum_provedor_exige_cartao(self):
        for spec in REGISTRY.values():
            self.assertFalse(spec.requires_card, spec.name)

    def test_todo_provedor_tem_limite_local_e_fontes_tem_teto_publicado(self):
        for spec in REGISTRY.values():
            self.assertTrue(spec.limits, spec.name)
            if spec.kind == "search":
                self.assertTrue(spec.published_free_limits, spec.name)

    def test_limite_local_nunca_passa_do_teto_gratuito_publicado(self):
        for spec in REGISTRY.values():
            teto = {(p.unit, p.window): p.maximum for p in spec.published_free_limits}
            for limite in spec.limits:
                chave = (limite.unit, limite.window)
                if chave in teto:
                    self.assertLessEqual(limite.maximum, teto[chave], spec.name)

    def test_provedor_pago_por_excedente_tem_limite_mensal_abaixo_do_teto(self):
        tavily = get_spec("tavily")
        self.assertLess(tavily.limits[0].maximum, tavily.published_free_limits[0].maximum)

    def test_catalogo_inicial(self):
        self.assertEqual(set(REGISTRY), {"hn_algolia", "github_issues", "stackexchange", "tavily", "groq_llm"})

    def test_provedores_excluidos_nao_estao_no_catalogo(self):
        for nome in ("cerebras", "brave", "reddit", "exa", "groq"):
            self.assertNotIn(nome, REGISTRY)

    def test_chaves_vem_de_variavel_de_ambiente(self):
        self.assertIsNone(get_spec("hn_algolia").key_env)
        self.assertEqual(get_spec("tavily").key_env, "TAVILY_API_KEY")
        self.assertEqual(get_spec("groq_llm").key_env, "GROQ_API_KEY")

    def test_groq_e_um_provedor_llm_separado_dos_coletores_de_busca(self):
        groq = get_spec("groq_llm")
        self.assertEqual(groq.kind, "llm")
        self.assertFalse(groq.requires_card)
        self.assertEqual([(item.unit, item.window, item.maximum) for item in groq.limits], [
            ("request", "hour", 2), ("request", "day", 6),
        ])
        self.assertEqual(groq.published_free_limits, ())
        self.assertIn("Documentos coletados", groq.data_sent)
        self.assertIn("não são enviados", groq.data_sent)
        self.assertIn("não consegue consultar o plano de cobrança", groq.notes)
        self.assertIn("não é um limite financeiro", groq.notes)
        self.assertIn("não faça upgrade", groq.notes)

    def test_provedor_desconhecido(self):
        with self.assertRaises(UnknownProvider):
            get_spec("inexistente")

    def test_limit_valida_entradas(self):
        with self.assertRaises(ValueError):
            Limit("request", "semana", 10)
        with self.assertRaises(ValueError):
            Limit("request", "day", 0)

    def test_janelas_conhecidas(self):
        self.assertEqual(set(WINDOWS), {"hour", "day", "month"})


if __name__ == "__main__":
    unittest.main()

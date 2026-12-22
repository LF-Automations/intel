import tempfile
import unittest
from pathlib import Path

from intel import investigations, knowledge_store, search_store
from intel.competitors import store
from intel.competitors.compare import build_matrix
from intel.competitors.discovery import find_mentions
from intel.competitors.identity import IdentityError, normalize_domain, normalize_name
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.migrations import migrate


def _save_evidence(conn, investigation_id: int, external_id: str, excerpt: str, *, status="needs_review"):
    hit = SearchHit(
        external_id=external_id, kind="story",
        url=f"https://example.org/{external_id}", target_url=None,
        title=f"Documento {external_id}", text=excerpt, author="autor",
        published_at="2026-10-01T10:00:00Z", score=1,
    )
    search_store.save_run(conn, SearchResult(
        provider="hn_algolia", query="mercado", params={}, total=1, hits=(hit,)
    ), investigation_id)
    doc = conn.execute(
        "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id=?",
        (external_id,),
    ).fetchone()["id"]
    return knowledge_store.criar_evidencia(
        conn, investigation_id=investigation_id, document_id=doc,
        excerpt=excerpt, evidence_type="institutional_information",
        review_status=status,
    )


class TestIdentity(unittest.TestCase):
    def test_nome_normaliza_caixa_acentos_e_pontuacao(self):
        self.assertEqual(normalize_name("Árvore-Cloud"), "arvore cloud")
        self.assertEqual(normalize_name("arvore cloud"), "arvore cloud")

    def test_dominio_normaliza_url_www_idna_e_caminho(self):
        self.assertEqual(normalize_domain("https://WWW.Exemplo.COM.br/precos"), "exemplo.com.br")
        self.assertEqual(normalize_domain("https://exämple.com"), "xn--exmple-cua.com")
        self.assertIsNone(normalize_domain(None))

    def test_dominio_invalido_e_recusado(self):
        for value in ("ftp://example.com", "localhost", "127.0.0.1", "https://user:pass@example.com", "a..com", "https://a.com:abc"):
            with self.subTest(value=value), self.assertRaises(IdentityError):
                normalize_domain(value)


class TestCompetitorStore(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conn = connect(Path(temp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        self.assertEqual(migrate(self.conn), len(__import__("intel.migrations", fromlist=["MIGRATIONS"]).MIGRATIONS))
        self.inv = investigations.criar(self.conn, "Mercado cloud")
        self.other_inv = investigations.criar(self.conn, "Outro mercado")
        self.ev1 = _save_evidence(
            self.conn, self.inv, "101", "Empresa Alpha oferece auditoria de recursos AWS."
        )
        self.ev2 = _save_evidence(
            self.conn, self.inv, "102", "O plano custa 99 BRL por mês."
        )
        self.ev_other = _save_evidence(
            self.conn, self.other_inv, "103", "Empresa Alpha em outro contexto."
        )

    def add_comp(self, name="Empresa Alpha", domain="https://www.alpha.example/pricing"):
        result = store.add_competitor(
            self.conn, investigation_id=self.inv, name=name, domain=domain,
            classification="direct", confidence=0.4,
        )
        return result["competitor"]["id"]

    def test_add_idempotente_por_dominio_e_reutiliza_entidade_global(self):
        first = self.add_comp()
        second = store.add_competitor(
            self.conn, investigation_id=self.inv, name="Alpha Inc.",
            domain="alpha.example", classification="indirect",
        )["competitor"]["id"]
        self.assertEqual(first, second)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM competitor").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM investigation_competitor").fetchone()[0], 1)
        aliases = {row[0] for row in self.conn.execute(
            "SELECT alias FROM competitor_alias WHERE competitor_id=?", (first,)
        )}
        self.assertEqual(aliases, {"Empresa Alpha", "Alpha Inc."})

    def test_entidade_sem_dominio_pode_receber_dominio_depois(self):
        first = store.add_competitor(
            self.conn, investigation_id=self.inv, name="Nova Empresa"
        )["competitor"]["id"]
        second = store.add_competitor(
            self.conn, investigation_id=self.inv, name="Nova Empresa",
            domain="nova.example",
        )["competitor"]["id"]
        self.assertEqual(first, second)
        row = self.conn.execute("SELECT primary_domain FROM competitor WHERE id=?", (first,)).fetchone()
        self.assertEqual(row[0], "nova.example")

    def test_mesma_entidade_pode_estar_em_investigacoes_diferentes(self):
        first = self.add_comp()
        result = store.add_competitor(
            self.conn, investigation_id=self.other_inv, name="Alpha",
            domain="alpha.example",
        )
        self.assertEqual(result["competitor"]["id"], first)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM competitor").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM investigation_competitor").fetchone()[0], 2)

    def test_nome_diferente_com_mesmo_dominio_vira_alias_da_mesma_entidade(self):
        first = self.add_comp("Alpha", "alpha.example")
        second = store.add_competitor(
            self.conn, investigation_id=self.inv, name="Beta", domain="alpha.example"
        )["competitor"]["id"]
        self.assertEqual(first, second)
        aliases = {row[0] for row in self.conn.execute(
            "SELECT alias FROM competitor_alias WHERE competitor_id=?", (first,)
        )}
        self.assertEqual(aliases, {"Alpha", "Beta"})

    def test_evidencia_de_outra_investigacao_e_recusada(self):
        comp = self.add_comp()
        with self.assertRaises(store.CompetitorError):
            store.add_relation_evidence(
                self.conn, investigation_id=self.inv, competitor_id=comp,
                evidence_id=self.ev_other,
            )

    def test_confirmacao_exige_evidencia_aceita_de_suporte(self):
        comp = self.add_comp()
        with self.assertRaises(store.CompetitorError):
            store.review_competitor(
                self.conn, investigation_id=self.inv, competitor_id=comp, status="confirmed"
            )
        store.add_relation_evidence(
            self.conn, investigation_id=self.inv, competitor_id=comp,
            evidence_id=self.ev1, relation="supports",
        )
        with self.assertRaises(store.CompetitorError):
            store.review_competitor(
                self.conn, investigation_id=self.inv, competitor_id=comp, status="confirmed"
            )
        knowledge_store.atualizar_revisao_evidencia(self.conn, self.ev1, "accepted", confirm_current_source=True)
        store.review_competitor(
            self.conn, investigation_id=self.inv, competitor_id=comp, status="confirmed"
        )
        row = store.get_competitor(self.conn, self.inv, comp)
        self.assertEqual(row["relation"]["review_status"], "confirmed")

    def test_fato_precisa_de_evidencia_e_nao_pode_ser_verificado_antes_de_aceitacao(self):
        comp = self.add_comp()
        with self.assertRaises(store.CompetitorError):
            store.add_fact(
                self.conn, investigation_id=self.inv, competitor_id=comp,
                attribute="pricing", value="R$ 99/mês", evidence_ids=[],
            )
        fact_id = store.add_fact(
            self.conn, investigation_id=self.inv, competitor_id=comp,
            attribute="pricing", value="Plano inicial", evidence_ids=[self.ev2],
            amount=99, currency="BRL", billing_period="monthly",
        )
        with self.assertRaises(store.CompetitorError):
            store.review_fact(
                self.conn, investigation_id=self.inv, fact_id=fact_id, status="verified"
            )
        knowledge_store.atualizar_revisao_evidencia(self.conn, self.ev2, "accepted", confirm_current_source=True)
        store.review_fact(
            self.conn, investigation_id=self.inv, fact_id=fact_id, status="verified"
        )
        fact = store.list_facts(self.conn, self.inv, comp)[0]
        self.assertEqual(fact["review_status"], "verified")
        self.assertEqual(fact["amount"], 99.0)
        self.assertEqual(fact["currency"], "BRL")

    def test_fato_preserva_observacoes_conflitantes(self):
        comp = self.add_comp()
        fact_a = store.add_fact(
            self.conn, investigation_id=self.inv, competitor_id=comp,
            attribute="pricing", value="Preço informado em página antiga",
            evidence_ids=[self.ev1], amount=79, currency="BRL", billing_period="monthly",
        )
        fact_b = store.add_fact(
            self.conn, investigation_id=self.inv, competitor_id=comp,
            attribute="pricing", value="Preço visto em outra página",
            evidence_ids=[self.ev2], amount=99, currency="BRL", billing_period="monthly",
        )
        self.assertNotEqual(fact_a, fact_b)
        self.assertEqual(len(store.list_facts(self.conn, self.inv, comp)), 2)

    def test_moeda_sem_valor_e_valor_sem_moeda_sao_recusados(self):
        comp = self.add_comp()
        for kwargs in (
            {"amount": 10, "currency": None},
            {"amount": None, "currency": "BRL"},
            {"amount": -1, "currency": "BRL"},
            {"amount": 10, "currency": "REAL"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(store.CompetitorError):
                store.add_fact(
                    self.conn, investigation_id=self.inv, competitor_id=comp,
                    attribute="pricing", value="Plano", evidence_ids=[self.ev1], **kwargs,
                )

    def test_comparacao_mostra_nao_documentado_em_vez_de_inferir_ausencia(self):
        comp = self.add_comp()
        store.add_fact(
            self.conn, investigation_id=self.inv, competitor_id=comp,
            attribute="feature", value="Auditoria de recursos AWS", evidence_ids=[self.ev1],
        )
        matrix = build_matrix(self.conn, self.inv)
        attrs = matrix["competitors"][comp]["attributes"]
        self.assertEqual(attrs["feature"][0]["value"], "Auditoria de recursos AWS")
        self.assertEqual(attrs["pricing"], [])
        self.assertIn("não documentado", matrix["limitations"][0].lower())
        self.assertEqual(matrix["coverage"]["documented_cells"], 1)

    def test_ligacao_de_fato_a_evidencia_de_outra_investigacao_e_bloqueada(self):
        comp = self.add_comp()
        fact_id = store.add_fact(
            self.conn, investigation_id=self.inv, competitor_id=comp,
            attribute="feature", value="Recurso X", evidence_ids=[self.ev1],
        )
        with self.assertRaises(store.CompetitorError):
            store.add_fact_evidence(
                self.conn, fact_id=fact_id, investigation_id=self.inv,
                evidence_id=self.ev_other,
            )

    def test_mencoes_lexicais_encontram_documentos_locais_sem_criar_evidencia(self):
        comp = self.add_comp("Empresa Alpha", "alpha.example")
        before = self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0]
        rows = find_mentions(self.conn, self.inv, comp, limit=10)
        self.assertTrue(rows)
        self.assertIn("Empresa Alpha", rows[0]["matched_aliases"])
        self.assertTrue(rows[0]["evidence"])
        after = self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(rows[0]["document"]["provider"], "hn_algolia")

    def test_revisao_humana_da_evidencia_valida_id_e_estado(self):
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.atualizar_revisao_evidencia(self.conn, 999, "accepted")
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.atualizar_revisao_evidencia(self.conn, self.ev1, "talvez")
        knowledge_store.atualizar_revisao_evidencia(self.conn, self.ev1, "accepted", confirm_current_source=True)
        row = knowledge_store.obter_evidencia(self.conn, self.ev1)
        self.assertEqual(row["review_status"], "accepted")


if __name__ == "__main__":
    unittest.main()

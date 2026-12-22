import tempfile
import unittest
from pathlib import Path

from intel import investigations, knowledge_store, search_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.migrations import migrate
from intel.problems import store


def _evidence(conn, investigation_id, external_id, *, url, author, text, country=None, status="needs_review"):
    hit = SearchHit(
        external_id=external_id, kind="story", url=url, target_url=None,
        title=f"Documento {external_id}", text=text, author=author,
        published_at="2026-10-01T10:00:00Z", score=1,
    )
    search_store.save_run(conn, SearchResult(
        provider="hn_algolia", query="cluster test", params={}, total=1, hits=(hit,)
    ), investigation_id)
    doc = conn.execute(
        "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id=?",
        (external_id,),
    ).fetchone()["id"]
    if country:
        conn.execute("UPDATE search_document SET country_context=? WHERE id=?", (country, doc))
    evidence_id = knowledge_store.criar_evidencia(
        conn, investigation_id=investigation_id, document_id=doc,
        excerpt=text, evidence_type="problem_report", review_status=status,
        context_scope="business_workflow",
    )
    return evidence_id, doc


class TestProblemClusters(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conn = connect(Path(temp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = investigations.criar(self.conn, "Operação empresarial")
        self.other_inv = investigations.criar(self.conn, "Outra investigação")
        self.ev1, self.doc1 = _evidence(
            self.conn, self.inv, "p-1", url="https://alpha.example/issue/1",
            author="Alice", text="A conciliação de pagamentos é manual e demorada.",
        )
        self.ev2, self.doc2 = _evidence(
            self.conn, self.inv, "p-2", url="https://beta.example/post/2",
            author="Bob", text="A conciliação de pagamentos é manual e demorada.", country="BR",
        )
        self.ev3, self.doc3 = _evidence(
            self.conn, self.inv, "p-3", url="https://gamma.example/post/3",
            author="Carol", text="Outro sistema automatiza a conciliação de pagamentos.",
        )
        self.other_ev, _ = _evidence(
            self.conn, self.other_inv, "p-other", url="https://other.example/issue/1",
            author="Dave", text="Problema em outra investigação.",
        )

    def _create(self):
        return store.create_cluster(
            self.conn, investigation_id=self.inv, label="Conciliação manual",
            statement="Prestadores enfrentam conciliação manual de pagamentos e faturas.",
            theme="billing", context_scope="business_workflow",
            target_segment_hypothesis="Prestadores de serviços",
        )[0]

    def _accept(self, evidence_id):
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence_id, "accepted", reason="Fonte original conferida", reviewer="tester",
            confirm_current_source=True,
        )

    def test_create_cluster_cria_claim_atomica_e_idempotente(self):
        cluster_id = self._create()
        repeated_id, created = store.create_cluster(
            self.conn, investigation_id=self.inv, label="CONCILIAÇÃO MANUAL!",
            statement="Prestadores enfrentam conciliação manual de pagamentos e faturas.",
            theme="billing", context_scope="business_workflow",
            target_segment_hypothesis="Prestadores de serviços",
        )
        self.assertEqual(cluster_id, repeated_id)
        self.assertFalse(created)
        row = store.get_cluster(self.conn, self.inv, cluster_id)
        self.assertEqual(row["claim_kind"], "hypothesis")
        self.assertEqual(row["claim_status"], "draft")
        self.assertEqual(row["review_status"], "candidate")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM claim").fetchone()[0], 1)

    def test_mesma_chave_com_statement_diferente_e_recusada_sem_claim_orfa(self):
        self._create()
        before = self.conn.execute("SELECT count(*) FROM claim").fetchone()[0]
        with self.assertRaises(store.ProblemError):
            store.create_cluster(
                self.conn, investigation_id=self.inv, label="Conciliação manual",
                statement="Uma hipótese diferente.",
            )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM claim").fetchone()[0], before)

    def test_evidencia_nao_aceita_so_pode_ser_contexto(self):
        cluster_id = self._create()
        with self.assertRaises(store.ProblemError):
            store.add_cluster_evidence(
                self.conn, investigation_id=self.inv, cluster_id=cluster_id,
                evidence_id=self.ev1, relation="supports",
            )
        self.assertTrue(store.add_cluster_evidence(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            evidence_id=self.ev1, relation="context",
        ))
        self.assertEqual(store.get_cluster(self.conn, self.inv, cluster_id)["summary"]["support_document_count"], 0)

    def test_suportes_aceitos_resumem_documentos_fontes_autores_paises_e_hashes(self):
        cluster_id = self._create()
        self._accept(self.ev1)
        self._accept(self.ev2)
        self._accept(self.ev3)
        # Simula dois documentos cujo conteúdo armazenado é idêntico; não contam
        # como duas confirmações independentes apenas por terem IDs diferentes.
        self.conn.execute(
            "UPDATE search_document SET content_hash='same-content-hash' WHERE id IN (?, ?)",
            (self.doc1, self.doc2),
        )
        store.add_cluster_evidence(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            evidence_id=self.ev1, relation="supports",
        )
        store.add_cluster_evidence(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            evidence_id=self.ev2, relation="supports",
        )
        store.add_cluster_evidence(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            evidence_id=self.ev3, relation="contradicts",
        )
        summary = store.get_cluster(self.conn, self.inv, cluster_id)["summary"]
        self.assertEqual(summary["support_document_count"], 2)
        self.assertEqual(summary["support_content_fingerprint_count"], 1)
        self.assertEqual(summary["possible_duplicate_documents"], 1)
        self.assertEqual(summary["contradiction_document_count"], 1)
        self.assertEqual(summary["support_source_domain_count"], 2)
        self.assertEqual(summary["support_known_author_count"], 2)
        self.assertEqual(summary["support_known_countries"], ["BR"])
        self.assertEqual(summary["support_country_unknown_document_count"], 1)

    def test_cluster_nao_pode_ser_aceito_sem_support_accepted(self):
        cluster_id = self._create()
        with self.assertRaisesRegex(store.ProblemError, "supports"):
            store.review_cluster(
                self.conn, investigation_id=self.inv, cluster_id=cluster_id,
                status="accepted", reason="Aprovado",
            )
        self.assertEqual(store.get_cluster(self.conn, self.inv, cluster_id)["review_status"], "candidate")

    def test_revisao_accepted_registra_evento_e_reabrir_apos_perda_do_ultimo_support(self):
        cluster_id = self._create()
        self._accept(self.ev1)
        store.add_cluster_evidence(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            evidence_id=self.ev1, relation="supports",
        )
        self.assertTrue(store.review_cluster(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            status="accepted", reason="Agrupamento conferido", reviewer="reviewer1",
        ))
        self.assertEqual(store.get_cluster(self.conn, self.inv, cluster_id)["review_status"], "accepted")
        # Quando a evidência perde o estado accepted, o trigger reabre o cluster.
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, self.ev1, "rejected", reason="Fonte não sustenta", reviewer="reviewer1"
        )
        result = store.get_cluster(self.conn, self.inv, cluster_id)
        self.assertEqual(result["review_status"], "needs_review")
        self.assertEqual(result["history"][-1]["reviewer"], "system")
        self.assertIn("deixou de estar accepted", result["history"][-1]["reason"])

    def test_remover_ultimo_link_support_reabre_cluster_aceito(self):
        cluster_id = self._create()
        self._accept(self.ev1)
        store.add_cluster_evidence(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            evidence_id=self.ev1, relation="supports",
        )
        store.review_cluster(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            status="accepted", reason="Agrupamento conferido",
        )
        claim_id = store.get_cluster(self.conn, self.inv, cluster_id)["claim_id"]
        self.conn.execute(
            "DELETE FROM claim_evidence WHERE claim_id=? AND evidence_id=? AND relation='supports'",
            (claim_id, self.ev1),
        )
        item = store.get_cluster(self.conn, self.inv, cluster_id)
        self.assertEqual(item["review_status"], "needs_review")
        self.assertIn("removida", item["history"][-1]["reason"])

    def test_nao_permite_evidencia_de_outra_investigacao(self):
        cluster_id = self._create()
        with self.assertRaises(store.ProblemError):
            store.add_cluster_evidence(
                self.conn, investigation_id=self.inv, cluster_id=cluster_id,
                evidence_id=self.other_ev, relation="context",
            )

    def test_candidates_exclui_historicas_por_padrao_e_filtra_status_escopo(self):
        self.conn.execute("UPDATE evidence SET classification_current=0 WHERE id=?", (self.ev2,))
        default_rows = store.list_problem_candidates(self.conn, self.inv)
        self.assertNotIn(self.ev2, {row["evidence_id"] for row in default_rows})
        all_rows = store.list_problem_candidates(
            self.conn, self.inv, status="all", scope="business_workflow", include_historical=True,
        )
        self.assertIn(self.ev2, {row["evidence_id"] for row in all_rows})
        self.assertNotIn(self.other_ev, {row["evidence_id"] for row in all_rows})

    def test_investigacao_inexistente_e_limite_invalido_sao_recusados(self):
        with self.assertRaises(store.ProblemError):
            store.list_clusters(self.conn, 999)
        with self.assertRaises(store.ProblemError):
            store.list_problem_candidates(self.conn, self.inv, limit=201)


if __name__ == "__main__":
    unittest.main()

import sqlite3
import tempfile
import unittest
from pathlib import Path

from intel import investigations, knowledge_store, search_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.migrations import migrate


def resultado(oid, *, url=None, title="Título", text="Trecho do documento"):
    hit = SearchHit(
        external_id=str(oid), kind="story",
        url=url or f"https://news.ycombinator.com/item?id={oid}",
        target_url=None, title=title, text=text, author="autor",
        published_at="2026-03-02T10:00:00Z", score=10,
    )
    return SearchResult(
        provider="hn_algolia", query="mercado", params={}, total=1, hits=(hit,)
    )


class TestKnowledgeStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv1 = investigations.criar(self.conn, "Mercado A")
        self.inv2 = investigations.criar(self.conn, "Mercado B")
        self.run1 = search_store.save_run(self.conn, resultado("100"), self.inv1)
        self.run2 = search_store.save_run(self.conn, resultado("100"), self.inv2)
        self.doc_id = self.conn.execute(
            "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id='100'"
        ).fetchone()["id"]

    def test_documento_global_pode_aparecer_em_buscas_e_investigacoes_diferentes(self):
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_document").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_hit").fetchone()[0], 2)
        docs = self.conn.execute(
            "SELECT DISTINCT document_id FROM search_hit ORDER BY document_id"
        ).fetchall()
        self.assertEqual([row[0] for row in docs], [self.doc_id])
        fontes = self.conn.execute("SELECT count(*) FROM research_source").fetchone()[0]
        self.assertEqual(fontes, 1)

    def test_documento_tem_hash_data_de_coleta_e_fonte(self):
        doc = self.conn.execute("SELECT * FROM search_document WHERE id=?", (self.doc_id,)).fetchone()
        self.assertEqual(len(doc["content_hash"]), 64)
        self.assertTrue(doc["collected_at"])
        source = self.conn.execute(
            "SELECT * FROM research_source WHERE id=?", (doc["source_id"],)
        ).fetchone()
        self.assertEqual(source["name"], "news.ycombinator.com")
        self.assertEqual(source["base_url"], "https://news.ycombinator.com")

    def test_mesmo_trecho_na_mesma_investigacao_nao_duplica_evidencia(self):
        kwargs = dict(
            investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Usuários relatam dificuldade de cobrança.",
            evidence_type="problem_report", theme="financeiro",
            classification_confidence=0.65,
        )
        a = knowledge_store.criar_evidencia(self.conn, **kwargs)
        b = knowledge_store.criar_evidencia(self.conn, **kwargs)
        self.assertEqual(a, b)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], 1)

    def test_escopo_contextual_e_persistido_e_validado(self):
        evidence_id = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Falha na integração da API", evidence_type="problem_report",
            context_scope="software_implementation",
        )
        row = knowledge_store.obter_evidencia(self.conn, evidence_id)
        self.assertEqual(row["context_scope"], "software_implementation")
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(
                self.conn, investigation_id=self.inv1, document_id=self.doc_id,
                excerpt="Outro trecho para escopo inválido", evidence_type="problem_report",
                context_scope="market_validated",
            )

    def test_mesmo_documento_gera_evidencias_contextuais_em_investigacoes_diferentes(self):
        a = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Dificuldade de cobrança", evidence_type="problem_report")
        b = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv2, document_id=self.doc_id,
            excerpt="Dificuldade de cobrança", evidence_type="product_complaint")
        self.assertNotEqual(a, b)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_document").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], 2)

    def test_evidencia_preserva_trecho_contexto_limitacoes_e_fonte(self):
        trecho = "  O processo manual consome muito tempo.  "
        eid = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt=trecho, evidence_type="negative_experience", context="Comentário",
            limitations="Relato individual", associated_date="2026-03-02")
        row = knowledge_store.obter_evidencia(self.conn, eid)
        self.assertEqual(row["excerpt"], trecho)
        self.assertEqual(row["context"], "Comentário")
        self.assertEqual(row["limitations"], "Relato individual")
        self.assertEqual(row["source_name"], "news.ycombinator.com")

    def test_evidencia_recusa_documento_ou_investigacao_inexistente(self):
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(
                self.conn, investigation_id=self.inv1, document_id=999,
                excerpt="Trecho", evidence_type="problem_report")
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(
                self.conn, investigation_id=999, document_id=self.doc_id,
                excerpt="Trecho", evidence_type="problem_report")

    def test_validacoes_de_evidencia(self):
        base = dict(investigation_id=self.inv1, document_id=self.doc_id,
                    excerpt="Trecho", evidence_type="problem_report")
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(self.conn, **{**base, "evidence_type": "inventado"})
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(self.conn, **{**base, "classification_confidence": 1.1})
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(self.conn, **{**base, "associated_date": "2025-02-30"})

    def test_alegacao_pode_ser_sustentada_e_contradita_por_evidencias(self):
        ev1 = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Relato de problema A", evidence_type="problem_report", review_status="needs_review")
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, ev1, "accepted", confirm_current_source=True,
        )
        run_other = search_store.save_run(self.conn, resultado("200", title="Outro relato"), self.inv1)
        doc_other = self.conn.execute(
            "SELECT id FROM search_document WHERE external_id='200'"
        ).fetchone()["id"]
        ev2 = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=doc_other,
            excerpt="Relato contrário B", evidence_type="positive_experience", review_status="needs_review")
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, ev2, "accepted", confirm_current_source=True,
        )
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1,
            text="O processo atual causa atrasos", claim_kind="hypothesis")
        self.assertTrue(knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim, evidence_id=ev1, relation="supports"))
        self.assertTrue(knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim, evidence_id=ev2, relation="contradicts"))
        self.assertFalse(knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim, evidence_id=ev1, relation="supports"))
        links = knowledge_store.listar_evidencias_da_alegacao(self.conn, claim)
        self.assertEqual({row["relation"] for row in links}, {"supports", "contradicts"})
        self.assertEqual(len(links), 2)


    def test_evidencia_nao_pode_nascer_accepted(self):
        with self.assertRaisesRegex(knowledge_store.KnowledgeError, "não pode nascer accepted"):
            knowledge_store.criar_evidencia(
                self.conn, investigation_id=self.inv1, document_id=self.doc_id,
                excerpt="Aceitação sem revisão", evidence_type="problem_report",
                review_status="accepted",
            )

    def test_content_kind_e_persistido_e_validado(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Pergunta sobre implementação técnica", evidence_type="problem_report",
            content_kind="technical_implementation_question",
        )
        row = knowledge_store.obter_evidencia(self.conn, evidence)
        self.assertEqual(row["content_kind"], "technical_implementation_question")
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(
                self.conn, investigation_id=self.inv1, document_id=self.doc_id,
                excerpt="Outro trecho", evidence_type="problem_report", content_kind="inventado",
            )

    def test_evidencia_nao_aceita_nao_sustenta_alegacao(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Evidência candidata", evidence_type="problem_report",
            review_status="needs_review",
        )
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Há um problema operacional")
        with self.assertRaisesRegex(knowledge_store.KnowledgeError, "accepted"):
            knowledge_store.relacionar_alegacao_evidencia(
                self.conn, claim_id=claim, evidence_id=evidence, relation="supports")
        with self.assertRaisesRegex(knowledge_store.KnowledgeError, "accepted"):
            knowledge_store.relacionar_alegacao_evidencia(
                self.conn, claim_id=claim, evidence_id=evidence, relation="contradicts")
        # Contexto pode ser anexado enquanto aguarda revisão, mas não sustenta a alegação.
        self.assertTrue(knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim, evidence_id=evidence, relation="context"))
        link = knowledge_store.listar_evidencias_da_alegacao(self.conn, claim)[0]
        self.assertEqual(link["evidence_review_status"], "needs_review")
        self.assertEqual(link["eligible_for_claim_assessment"], 0)

    def test_evidencia_rejeitada_nao_pode_ser_vinculada_nem_como_contexto(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Evidência rejeitada", evidence_type="problem_report",
            review_status="rejected",
        )
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Hipótese")
        for relation in ("supports", "contradicts", "context"):
            with self.assertRaisesRegex(knowledge_store.KnowledgeError, "rejeitada"):
                knowledge_store.relacionar_alegacao_evidencia(
                    self.conn, claim_id=claim, evidence_id=evidence, relation=relation)

    def test_historico_registra_transicoes_sem_repetir_estado_igual(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Evidência para histórico", evidence_type="problem_report",
            review_status="needs_review",
        )
        self.assertTrue(knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence, "accepted", reason="Fonte original conferida", reviewer="reviewer1",
            confirm_current_source=True))
        self.assertTrue(knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence, "rejected", reason="Trecho não sustenta a alegação", reviewer="reviewer1"))
        self.assertFalse(knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence, "rejected", reason="Sem mudança", reviewer="reviewer1"))
        history = knowledge_store.listar_historico_revisao_evidencia(self.conn, evidence)
        self.assertEqual(len(history), 2)
        self.assertEqual((history[0]["previous_status"], history[0]["new_status"]), ("needs_review", "accepted"))
        self.assertEqual(history[0]["reason"], "Fonte original conferida")
        self.assertEqual(history[0]["reviewer"], "reviewer1")
        self.assertEqual((history[1]["previous_status"], history[1]["new_status"]), ("accepted", "rejected"))

    def test_evidencia_aceita_pode_sustentar_alegacao_e_mudanca_invalida_cadeia(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Relato confirmado", evidence_type="problem_report",
            review_status="needs_review",
        )
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence, "accepted", confirm_current_source=True,
        )
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Há dificuldade comprovada")
        knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim, evidence_id=evidence, relation="supports")
        conclusion = knowledge_store.criar_conclusao(
            self.conn, investigation_id=self.inv1, text="Conclusão aceita",
            conclusion_type="finding", status="accepted")
        knowledge_store.relacionar_conclusao_alegacao(
            self.conn, conclusion_id=conclusion, claim_id=claim, relation="supports")
        self.conn.execute("UPDATE claim SET status='supported' WHERE id=?", (claim,))

        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence, "rejected", reason="Revisão corrigida")
        claim_row = self.conn.execute("SELECT status FROM claim WHERE id=?", (claim,)).fetchone()
        conclusion_row = self.conn.execute("SELECT status FROM conclusion WHERE id=?", (conclusion,)).fetchone()
        self.assertEqual(claim_row["status"], "needs_review")
        self.assertEqual(conclusion_row["status"], "needs_review")
        link = knowledge_store.listar_evidencias_da_alegacao(self.conn, claim)[0]
        self.assertEqual(link["eligible_for_claim_assessment"], 0)

    def test_integridade_e_reforcada_por_trigger_sql(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Evidência não revisada para trigger", evidence_type="problem_report",
            review_status="needs_review",
        )
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Alegação do trigger")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO claim_evidence(claim_id, evidence_id, investigation_id, relation) "
                "VALUES (?, ?, ?, 'supports')", (claim, evidence, self.inv1),
            )

    def test_trigger_tambem_bloqueia_update_para_suporte_sem_aceite(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Evidência contextual ainda não revisada", evidence_type="problem_report",
            review_status="needs_review",
        )
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Alegação para teste de update")
        knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim, evidence_id=evidence, relation="context")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE claim_evidence SET relation='supports' WHERE claim_id=? AND evidence_id=?",
                (claim, evidence),
            )

    def test_nao_permite_evidencia_de_outra_investigacao_na_alegacao(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv2, document_id=self.doc_id,
            excerpt="Evidência B", evidence_type="problem_report")
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Hipótese A")
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.relacionar_alegacao_evidencia(
                self.conn, claim_id=claim, evidence_id=evidence, relation="supports")

    def test_conclusao_rastreia_alegacoes_e_evidencias(self):
        evidence = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv1, document_id=self.doc_id,
            excerpt="Um relato relevante", evidence_type="problem_report", review_status="needs_review")
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence, "accepted", confirm_current_source=True,
        )
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Há sinal de dificuldade operacional")
        knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim, evidence_id=evidence, relation="supports")
        conclusion = knowledge_store.criar_conclusao(
            self.conn, investigation_id=self.inv1,
            text="Vale investigar o segmento", conclusion_type="opportunity", confidence=0.4)
        knowledge_store.relacionar_conclusao_alegacao(
            self.conn, conclusion_id=conclusion, claim_id=claim, relation="qualifies", position=1)
        row, chain = knowledge_store.obter_cadeia_conclusao(self.conn, conclusion)
        self.assertEqual(row["text"], "Vale investigar o segmento")
        self.assertEqual(len(chain), 1)
        self.assertEqual(chain[0]["claim"]["claim_text"], "Há sinal de dificuldade operacional")
        self.assertEqual(chain[0]["evidence"][0]["excerpt"], "Um relato relevante")

    def test_nao_permite_alegacao_de_outra_investigacao_na_conclusao(self):
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv2, text="Hipótese B")
        conclusion = knowledge_store.criar_conclusao(
            self.conn, investigation_id=self.inv1, text="Conclusão A")
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.relacionar_conclusao_alegacao(
                self.conn, conclusion_id=conclusion, claim_id=claim)

    def test_estado_inicial_de_alegacoes_e_conclusoes_nao_as_apresenta_como_fatos(self):
        claim = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.inv1, text="Possível dor", claim_kind="hypothesis")
        conclusion = knowledge_store.criar_conclusao(
            self.conn, investigation_id=self.inv1, text="Oportunidade possível",
            conclusion_type="opportunity")
        c = self.conn.execute("SELECT claim_kind, status FROM claim WHERE id=?", (claim,)).fetchone()
        d = self.conn.execute("SELECT status FROM conclusion WHERE id=?", (conclusion,)).fetchone()
        self.assertEqual(tuple(c), ("hypothesis", "draft"))
        self.assertEqual(d["status"], "draft")


if __name__ == "__main__":
    unittest.main()

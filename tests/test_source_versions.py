import sqlite3
import tempfile
import unittest
from pathlib import Path

from intel import investigations, knowledge_store, search_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.migrations import migrate


def _save(conn, investigation_id, *, text, title="Fonte versionada", score=1):
    hit = SearchHit(
        external_id="documento-estavel", kind="story",
        url="https://example.test/documento", target_url=None,
        title=title, text=text, author="autora", published_at="2026-11-10T12:00:00Z",
        score=score,
    )
    return search_store.save_run(
        conn,
        SearchResult(
            provider="hn_algolia", query="consulta versionamento", params={},
            total=1, hits=(hit,),
        ),
        investigation_id,
    )


class TestSourceVersions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conn = connect(Path(temp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.investigation_id = investigations.criar(self.conn, "Versionamento de fontes")
        _save(
            self.conn, self.investigation_id,
            text="A equipe realiza conciliação de pagamentos manualmente.",
        )
        self.document_id = self.conn.execute(
            "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id=?",
            ("documento-estavel",),
        ).fetchone()["id"]

    def _current_version(self):
        return self.conn.execute(
            "SELECT current_version_id FROM search_document WHERE id=?",
            (self.document_id,),
        ).fetchone()["current_version_id"]

    def _create_evidence(self, *, excerpt="A equipe realiza conciliação de pagamentos manualmente.", source_version_id=None):
        return knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.investigation_id,
            document_id=self.document_id, excerpt=excerpt,
            evidence_type="problem_report", context_scope="business_workflow",
            review_status="needs_review", source_version_id=source_version_id,
        )

    def test_snapshot_exige_transacao_e_id_de_versao_valido(self):
        from intel.source_versions import ensure_current_version
        with self.assertRaisesRegex(RuntimeError, "dentro de uma transação"):
            ensure_current_version(self.conn, self.document_id)
        with self.assertRaisesRegex(knowledge_store.KnowledgeError, "source_version_id"):
            knowledge_store.criar_evidencia(
                self.conn, investigation_id=self.investigation_id,
                document_id=self.document_id, excerpt="Trecho com versão inválida.",
                evidence_type="problem_report", source_version_id=True,
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)

    def test_coleta_inalterada_nao_cria_outra_versao(self):
        original_version = self._current_version()
        _save(
            self.conn, self.investigation_id,
            text="A equipe realiza conciliação de pagamentos manualmente.", score=99,
        )
        self.assertEqual(self._current_version(), original_version)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM search_document_version WHERE document_id=?",
                (self.document_id,),
            ).fetchone()[0],
            1,
        )

    def test_mudanca_de_fonte_preserva_origem_reabre_cadeia_e_permite_revisao_nova(self):
        origin_version_id = self._current_version()
        evidence_id = self._create_evidence(source_version_id=origin_version_id)
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence_id, "accepted",
            reason="Versão original conferida", reviewer="tester",
            confirm_current_source=True,
        )
        claim_id = knowledge_store.criar_alegacao(
            self.conn, investigation_id=self.investigation_id,
            text="A conciliação manual é um problema operacional.",
        )
        knowledge_store.relacionar_alegacao_evidencia(
            self.conn, claim_id=claim_id, evidence_id=evidence_id, relation="supports",
        )
        self.conn.execute("UPDATE claim SET status='supported' WHERE id=?", (claim_id,))
        conclusion_id = knowledge_store.criar_conclusao(
            self.conn, investigation_id=self.investigation_id,
            text="Há sinal de trabalho manual na conciliação.",
            conclusion_type="finding", status="accepted",
        )
        knowledge_store.relacionar_conclusao_alegacao(
            self.conn, conclusion_id=conclusion_id, claim_id=claim_id,
        )

        origin = self.conn.execute(
            "SELECT version_hash, content_hash, text FROM search_document_version WHERE id=?",
            (origin_version_id,),
        ).fetchone()
        _save(
            self.conn, self.investigation_id,
            title="Fonte versionada — atualização",
            text="A equipe passou a automatizar a conciliação de pagamentos.",
        )
        current_version_id = self._current_version()
        self.assertNotEqual(current_version_id, origin_version_id)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM search_document_version WHERE document_id=?",
                (self.document_id,),
            ).fetchone()[0],
            2,
        )

        evidence = knowledge_store.obter_evidencia(self.conn, evidence_id)
        self.assertEqual(evidence["origin_version_id"], origin_version_id)
        self.assertIsNone(evidence["reviewed_version_id"])
        self.assertEqual(evidence["review_status"], "needs_review")
        self.assertEqual(evidence["source_version_status"], "superseded")
        self.assertEqual(evidence["review_version_status"], "unreviewed")
        self.assertEqual(evidence["origin_version_hash"], origin["version_hash"])
        self.assertEqual(origin["text"], "A equipe realiza conciliação de pagamentos manualmente.")
        self.assertEqual(
            self.conn.execute("SELECT status FROM claim WHERE id=?", (claim_id,)).fetchone()["status"],
            "needs_review",
        )
        self.assertEqual(
            self.conn.execute("SELECT status FROM conclusion WHERE id=?", (conclusion_id,)).fetchone()["status"],
            "needs_review",
        )

        event = knowledge_store.listar_historico_revisao_evidencia(self.conn, evidence_id)[-1]
        self.assertEqual(event["previous_status"], "accepted")
        self.assertEqual(event["new_status"], "needs_review")
        self.assertEqual(event["source_version_id"], current_version_id)
        self.assertEqual(event["previous_reviewed_version_id"], origin_version_id)
        self.assertIsNone(event["reviewed_version_id"])

        # O banco não permite limpar a versão atual nem alterar snapshots históricos.
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE search_document SET current_version_id=NULL WHERE id=?",
                (self.document_id,),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE search_document_version SET text='conteúdo adulterado' WHERE id=?",
                (origin_version_id,),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE evidence SET review_status='accepted' WHERE id=?",
                (evidence_id,),
            )

        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence_id, "accepted",
            reason="Versão atual conferida", reviewer="tester",
            confirm_current_source=True,
        )
        evidence = knowledge_store.obter_evidencia(self.conn, evidence_id)
        self.assertEqual(evidence["origin_version_id"], origin_version_id)
        self.assertEqual(evidence["reviewed_version_id"], current_version_id)
        self.assertEqual(evidence["source_version_status"], "superseded")
        self.assertEqual(evidence["review_version_status"], "current")
        link = knowledge_store.listar_evidencias_da_alegacao(self.conn, claim_id)[0]
        self.assertEqual(link["eligible_for_claim_assessment"], 1)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_revisao_detecta_nova_versao_antes_de_aceitar_e_registra_transicao_real(self):
        evidence_id = self._create_evidence(source_version_id=self._current_version())
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence_id, "accepted", confirm_current_source=True,
            reason="Versão inicial conferida", reviewer="tester",
        )
        # Simula metadado/texto atualizado antes de save_run; a rotina de revisão
        # também deve detectar a mudança antes de vincular a decisão à nova versão.
        self.conn.execute(
            "UPDATE search_document SET text=? WHERE id=?",
            ("A equipe agora concilia os pagamentos automaticamente.", self.document_id),
        )
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence_id, "accepted", confirm_current_source=True,
            reason="Nova versão conferida", reviewer="tester",
        )
        history = knowledge_store.listar_historico_revisao_evidencia(self.conn, evidence_id)
        self.assertEqual(history[-2]["new_status"], "needs_review")
        self.assertEqual(history[-1]["previous_status"], "needs_review")
        self.assertEqual(history[-1]["new_status"], "accepted")
        evidence = knowledge_store.obter_evidencia(self.conn, evidence_id)
        self.assertEqual(evidence["review_version_status"], "current")
        self.assertEqual(evidence["review_status"], "accepted")

    def test_analisador_nao_vincula_trecho_a_versao_diferente_da_examinada(self):
        stale_version_id = self._current_version()
        _save(
            self.conn, self.investigation_id,
            text="A equipe usa uma integração automatizada de pagamentos.",
        )
        with self.assertRaisesRegex(knowledge_store.KnowledgeError, "fonte mudou durante a análise"):
            self._create_evidence(
                excerpt="Trecho analisado antes da atualização da fonte.",
                source_version_id=stale_version_id,
            )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

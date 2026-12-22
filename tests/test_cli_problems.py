import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.cli import main
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.investigations import criar
from intel.knowledge_store import atualizar_revisao_evidencia, criar_evidencia
from intel.migrations import migrate
from intel.search_store import save_run


class TestCliProblems(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "intel.db"
        conn = connect(self.db_path)
        migrate(conn)
        self.inv = criar(conn, "Problemas CLI")
        self.evidence_id = self._save_evidence(
            conn, "cli-problem-1", "Relato: conciliação manual de pagamentos consome tempo.",
        )
        conn.close()
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _save_evidence(self, conn, external_id, text):
        hit = SearchHit(
            external_id=external_id, kind="comment",
            url=f"https://example.org/{external_id}", target_url=None,
            title="Conciliação manual", text=text, author="public-user",
            published_at="2026-10-10T10:00:00Z", score=2,
        )
        save_run(conn, SearchResult(
            provider="hn_algolia", query="billing", params={}, total=1, hits=(hit,)
        ), self.inv)
        doc_id = conn.execute(
            "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id=?",
            (external_id,),
        ).fetchone()["id"]
        return criar_evidencia(
            conn, investigation_id=self.inv, document_id=doc_id, excerpt=text,
            evidence_type="problem_report", review_status="needs_review",
            context_scope="business_workflow", classifier_name="manual",
        )

    def run_cli(self, args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        self.assertEqual(code, expected, msg=f"stdout={out.getvalue()} stderr={err.getvalue()}")
        return out.getvalue(), err.getvalue()

    def test_candidates_exibe_contexto_sem_aceitar_evidencia(self):
        output, _ = self.run_cli(["problems", "candidates", str(self.inv)])
        self.assertIn(f"Evidência #{self.evidence_id} [needs_review]", output)
        self.assertIn("país desconhecido", output)
        self.assertIn("Somente evidências accepted", output)
        conn = connect(self.db_path)
        try:
            status = conn.execute(
                "SELECT review_status FROM evidence WHERE id=?", (self.evidence_id,)
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(status, "needs_review")

    def test_workflow_cria_cluster_associa_e_revisa(self):
        self.run_cli([
            "evidence", "review", str(self.evidence_id), "--status", "accepted", "--confirm-current-source",
            "--reason", "Fonte original conferida",
        ])
        output, _ = self.run_cli([
            "problems", "cluster", "add", str(self.inv), "Conciliação manual",
            "--statement", "Prestadores enfrentam conciliação manual de pagamentos.",
            "--theme", "billing", "--scope", "business_workflow",
            "--segment", "Prestadores de serviços",
        ])
        self.assertIn("Cluster #1 criado", output)
        self.run_cli([
            "problems", "cluster", "evidence", "add", str(self.inv), "1",
            str(self.evidence_id), "--relation", "supports",
            "--rationale", "O trecho descreve o processo manual.",
        ])
        self.run_cli([
            "problems", "cluster", "review", str(self.inv), "1",
            "--status", "accepted", "--reason", "Mesmo problema após leitura da fonte",
            "--reviewer", "tester",
        ])
        listing, _ = self.run_cli(["problems", "cluster", "list", str(self.inv)])
        self.assertIn("[accepted] Conciliação manual", listing)
        self.assertIn("supports=1 docs/1 hashes", listing)
        detail, _ = self.run_cli(["problems", "cluster", "show", str(self.inv), "1"])
        self.assertIn("Documentos de suporte accepted: 1", detail)
        self.assertIn(f"Evidência #{self.evidence_id} [accepted] supports", detail)
        self.assertIn("Mesmo problema após leitura da fonte", detail)

    def test_suporte_de_evidencia_nao_aceita_e_bloqueado(self):
        self.run_cli([
            "problems", "cluster", "add", str(self.inv), "Conciliação manual",
            "--statement", "Prestadores enfrentam conciliação manual de pagamentos.",
        ])
        _, err = self.run_cli([
            "problems", "cluster", "evidence", "add", str(self.inv), "1",
            str(self.evidence_id), "--relation", "supports",
        ], expected=1)
        self.assertIn("precisa estar accepted", err)

    def test_cluster_nao_pode_ser_aceito_sem_support(self):
        self.run_cli([
            "problems", "cluster", "add", str(self.inv), "Conciliação manual",
            "--statement", "Prestadores enfrentam conciliação manual de pagamentos.",
        ])
        _, err = self.run_cli([
            "problems", "cluster", "review", str(self.inv), "1",
            "--status", "accepted", "--reason", "Revisado",
        ], expected=1)
        self.assertIn("ao menos uma evidência accepted como supports", err)

    def test_argumentos_invalidos_e_cluster_ausente_sao_recusados(self):
        _, err = self.run_cli(["problems", "cluster", "show", str(self.inv), "999"], expected=1)
        self.assertIn("não encontrado", err)
        _, err = self.run_cli(["problems", "cluster", "add", "999", "Problema", "--statement", "Algo acontece"], expected=1)
        self.assertIn("Investigação não encontrada", err)


if __name__ == "__main__":
    unittest.main()

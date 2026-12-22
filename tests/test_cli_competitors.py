import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from intel.cli import main
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.investigations import criar
from intel.migrations import migrate
from intel.search_store import save_run


class TestCliCompetitors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "intel.db"
        conn = connect(self.db)
        migrate(conn)
        self.inv = criar(conn, "CloudOps CLI")
        hit = SearchHit(
            external_id="c-1", kind="story", url="https://example.org/alpha",
            target_url=None, title="Alpha cloud audit", text="Alpha offers cloud resource audit.",
            author="public", published_at="2026-10-01T00:00:00Z", score=1,
        )
        save_run(conn, SearchResult(
            provider="hn_algolia", query="alpha", params={}, total=1, hits=(hit,)
        ), self.inv)
        doc = conn.execute("SELECT id FROM search_document WHERE external_id='c-1'").fetchone()[0]
        from intel.knowledge_store import criar_evidencia
        self.evidence_id = criar_evidencia(
            conn, investigation_id=self.inv, document_id=doc,
            excerpt="Alpha offers cloud resource audit.",
            evidence_type="institutional_information", review_status="needs_review",
        )
        conn.close()
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, args, expected=0):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        self.assertEqual(code, expected, msg=f"stdout={out.getvalue()} stderr={err.getvalue()}")
        return out.getvalue(), err.getvalue()

    def test_workflow_add_review_fact_and_compare_json(self):
        output, _ = self.run_cli([
            "competitors", "add", str(self.inv), "Alpha Cloud", "--domain", "alpha.example",
            "--classification", "direct",
        ])
        self.assertIn("candidato", output)
        self.run_cli([
            "evidence", "review", str(self.evidence_id), "--status", "accepted", "--confirm-current-source",
        ])
        self.run_cli([
            "competitors", "evidence", "add", str(self.inv), "1", str(self.evidence_id),
            "--relation", "supports",
        ])
        self.run_cli([
            "competitors", "review", str(self.inv), "1", "--status", "confirmed",
        ])
        fact_output, _ = self.run_cli([
            "competitors", "fact", "add", str(self.inv), "1",
            "--attribute", "feature", "--value", "Auditoria de recursos cloud",
            "--evidence", str(self.evidence_id),
        ])
        self.assertIn("Fato candidato #1", fact_output)
        self.run_cli([
            "competitors", "fact", "review", str(self.inv), "1", "--status", "verified",
        ])
        listing, _ = self.run_cli(["competitors", "list", str(self.inv)])
        self.assertIn("confirmed", listing)
        show, _ = self.run_cli(["competitors", "show", str(self.inv), "1"])
        self.assertIn("Auditoria de recursos cloud", show)
        matrix, _ = self.run_cli([
            "competitors", "compare", str(self.inv), "--format", "json",
        ])
        data = json.loads(matrix)
        self.assertEqual(data["competitors"]["1"]["attributes"]["feature"][0]["status"], "verified")
        self.assertGreater(data["coverage"]["ratio"], 0)

    def test_fact_review_verified_sem_evidencia_aceita_retorna_erro(self):
        self.run_cli(["competitors", "add", str(self.inv), "Alpha Cloud"])
        self.run_cli([
            "competitors", "fact", "add", str(self.inv), "1", "--attribute", "feature",
            "--value", "Auditoria", "--evidence", str(self.evidence_id),
        ])
        _, err = self.run_cli([
            "competitors", "fact", "review", str(self.inv), "1", "--status", "verified",
        ], expected=1)
        self.assertIn("evidência de suporte", err)

    def test_mentions_mostra_pistas_do_corpus_local(self):
        self.run_cli(["competitors", "add", str(self.inv), "Alpha Cloud"])
        output, _ = self.run_cli([
            "competitors", "mentions", str(self.inv), "1",
        ])
        self.assertIn("Menções candidatas", output)
        self.assertIn("Alpha cloud audit", output)
        self.assertIn("não confirmação", output)

    def test_alias_singular_e_aceito(self):
        output, _ = self.run_cli(["competitor", "add", str(self.inv), "Alpha"])
        self.assertIn("Concorrente #1", output)


if __name__ == "__main__":
    unittest.main()

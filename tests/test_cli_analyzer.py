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
from intel.migrations import migrate
from intel.search_store import save_run


class TestCliAnalyzer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "intel.db"
        conn = connect(self.db)
        migrate(conn)
        self.inv = criar(conn, "Análise CLI", since="2025-01-01", until="2026-12-31")
        hit = SearchHit(
            external_id="cli-1", kind="comment",
            url="https://news.ycombinator.com/item?id=cli-1", target_url=None,
            title="", text="Manual process is a pain point and wastes time.",
            author="tester", published_at="2026-03-02T10:00:00Z", score=1,
        )
        save_run(conn, SearchResult(
            provider="hn_algolia", query="test", params={}, total=1, hits=(hit,)
        ), self.inv)
        conn.close()
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_analyze_cria_evidencias_e_informa_que_sao_candidatas(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["analyze", str(self.inv)])
        self.assertEqual(code, 0)
        self.assertIn("Estado: completed", output.getvalue())
        self.assertIn("Evidências candidatas criadas:", output.getvalue())
        self.assertIn("needs_review", output.getvalue())

    def test_evidence_list_e_show(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["analyze", str(self.inv)]), 0)
        listing = io.StringIO()
        with contextlib.redirect_stdout(listing):
            self.assertEqual(main(["evidence", "list", "--investigation", str(self.inv)]), 0)
        self.assertIn("problem_report", listing.getvalue())
        show = io.StringIO()
        with contextlib.redirect_stdout(show):
            self.assertEqual(main(["evidence", "show", "1"]), 0)
        self.assertIn("Trecho original:", show.getvalue())
        self.assertIn("URL:", show.getvalue())
        self.assertIn("natureza do conteúdo", show.getvalue().lower())
        self.assertIn("escopo de contexto", show.getvalue().lower())
        self.assertIn("força heurística", show.getvalue().lower())


    def test_review_registra_motivo_e_history_mostra_transicoes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["analyze", str(self.inv)]), 0)
        review = io.StringIO()
        with contextlib.redirect_stdout(review):
            code = main([
                "evidence", "review", "1", "--status", "accepted", "--confirm-current-source",
                "--reason", "Fonte original conferida", "--reviewer", "tester",
            ])
        self.assertEqual(code, 0)
        self.assertIn("revisão atualizada para accepted", review.getvalue())
        history = io.StringIO()
        with contextlib.redirect_stdout(history):
            code = main(["evidence", "history", "1"])
        self.assertEqual(code, 0)
        self.assertIn("needs_review -> accepted", history.getvalue())
        self.assertIn("Fonte original conferida", history.getvalue())
        self.assertIn("tester", history.getvalue())

    def test_review_mesmo_estado_nao_cria_evento(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["analyze", str(self.inv)]), 0)
        review = io.StringIO()
        with contextlib.redirect_stdout(review):
            code = main(["evidence", "review", "1", "--status", "needs_review"])
        self.assertEqual(code, 0)
        self.assertIn("já estava em needs_review", review.getvalue())
        history = io.StringIO()
        with contextlib.redirect_stdout(history):
            main(["evidence", "history", "1"])
        self.assertIn("Nenhuma transição registrada", history.getvalue())

    def test_history_mostra_execucao_de_analise(self):
        with contextlib.redirect_stdout(io.StringIO()):
            main(["analyze", str(self.inv)])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["analysis", "runs", str(self.inv)])
        self.assertEqual(code, 0)
        self.assertIn("completed", output.getvalue())

    def test_investigacao_sem_documentos_nao_gera_conclusao_de_ausencia(self):
        temp_inv = None
        conn = connect(self.db)
        try:
            temp_inv = criar(conn, "Sem documentos")
        finally:
            conn.close()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["analyze", str(temp_inv)])
        self.assertEqual(code, 0)
        self.assertIn("não prova ausência de problemas", output.getvalue())

    def test_argumentos_invalidos_sao_recusados(self):
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            code = main(["analyze", "999"])
        self.assertEqual(code, 1)
        self.assertIn("não encontrada", error.getvalue())


if __name__ == "__main__":
    unittest.main()

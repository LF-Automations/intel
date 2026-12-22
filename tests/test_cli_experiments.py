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
from intel.knowledge_store import criar_evidencia
from intel.migrations import migrate
from intel.opportunities import store as opportunity_store
from intel.problems import store as problem_store
from intel.search_store import save_run


class TestCliExperiments(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "intel.db"
        conn = connect(self.db_path)
        migrate(conn)
        self.inv = criar(conn, "Experimentos CLI")
        cluster, _ = problem_store.create_cluster(
            conn, investigation_id=self.inv, label="Entrada de faturas",
            statement="Empresas digitam dados de faturas manualmente.",
            context_scope="business_workflow",
        )
        self.opportunity_id, _ = opportunity_store.create_opportunity(
            conn, investigation_id=self.inv, cluster_id=cluster,
            title="Automação de faturas", statement="Hipótese de reduzir digitação manual.",
        )
        hit = SearchHit(
            external_id="cli-evidence", kind="story", url="https://example.com/cli-evidence",
            target_url=None, title="Relato", text="A equipe digita dados manualmente.",
            author="autor", published_at="2026-05-01T10:00:00Z", score=None,
        )
        save_run(conn, SearchResult(
            provider="hn_algolia", query="invoice", params={}, total=1, hits=(hit,),
        ), self.inv)
        document_id = conn.execute(
            "SELECT id FROM search_document WHERE external_id='cli-evidence'"
        ).fetchone()["id"]
        self.evidence_id = criar_evidencia(
            conn, investigation_id=self.inv, document_id=document_id,
            excerpt="A equipe digita dados manualmente.", evidence_type="problem_report",
            review_status="needs_review",
        )
        conn.close()
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        self.assertEqual(code, expected, msg=f"stdout={out.getvalue()} stderr={err.getvalue()}")
        return out.getvalue(), err.getvalue()

    def _add_experiment(self):
        output, _ = self.run_cli([
            "opportunities", "experiment", "add", str(self.inv), str(self.opportunity_id),
            "--title", "Entrevistas com financeiro",
            "--hypothesis", "Pequenas empresas gastam tempo digitando dados de faturas.",
            "--audience", "Responsáveis pelo financeiro de pequenas empresas.",
            "--method", "Entrevistas semiestruturadas.",
            "--success-criteria", "Pelo menos 4 de 8 relatam recorrência e impacto.",
            "--failure-criteria", "A maioria não reconhece esse fluxo como problema.",
            "--target-sample", "8",
        ])
        self.assertIn("Experimento #1 criado", output)

    def _start(self):
        self.run_cli([
            "opportunities", "experiment", "status", str(self.inv), "1", "--status", "planned",
        ])
        self.run_cli([
            "opportunities", "experiment", "status", str(self.inv), "1", "--status", "running",
        ])

    def test_cli_ciclo_completo_de_experimento_observacao_e_evidencia(self):
        self._add_experiment()
        listing, _ = self.run_cli([
            "opportunities", "experiment", "list", str(self.inv), str(self.opportunity_id),
        ])
        self.assertIn("[draft] Entrevistas com financeiro", listing)
        self.run_cli([
            "opportunities", "experiment", "update", str(self.inv), "1",
            "--target-sample", "10", "--reason", "Recrutamento ampliado.",
        ])
        self._start()
        observation, _ = self.run_cli([
            "opportunities", "experiment", "observation", "add", str(self.inv), "1",
            "--type", "interview", "--summary", "Pessoa do financeiro relata digitação recorrente.",
            "--quantity", "2", "--interpretation", "Relato qualitativo, não prevalência.",
        ])
        self.assertIn("Observação #1 registrada", observation)
        linked, _ = self.run_cli([
            "opportunities", "experiment", "observation", "evidence", "add",
            str(self.inv), "1", "1", str(self.evidence_id),
            "--relation", "supports", "--rationale", "Trecho compatível com o relato.",
        ])
        self.assertIn("vinculada", linked)
        self.assertIn("não foi alterado", linked)
        observations, _ = self.run_cli([
            "opportunities", "experiment", "observation", "list", str(self.inv), "1",
        ])
        self.assertIn("[interview]", observations)
        self.assertIn("needs_review", observations)
        detail, _ = self.run_cli([
            "opportunities", "experiment", "show", str(self.inv), "1",
        ])
        self.assertIn("Evidência #1 [needs_review]", detail)
        self.run_cli([
            "opportunities", "experiment", "status", str(self.inv), "1",
            "--status", "completed", "--result", "supports",
            "--result-summary", "A observação apoia a hipótese, ainda sem comprovar mercado.",
        ])
        result, _ = self.run_cli([
            "opportunities", "experiment", "show", str(self.inv), "1",
        ])
        self.assertIn("Resultado: supports", result)
        _, err = self.run_cli([
            "opportunities", "experiment", "observation", "add", str(self.inv), "1",
            "--type", "interview", "--summary", "Tentativa posterior.",
        ], expected=1)
        self.assertIn("somente enquanto", err)

    def test_cli_recusa_concluir_sem_resultado_humano_e_cancelar_sem_motivo(self):
        self._add_experiment()
        self._start()
        _, err = self.run_cli([
            "opportunities", "experiment", "status", str(self.inv), "1", "--status", "completed",
        ], expected=1)
        self.assertIn("--result", err)
        _, err = self.run_cli([
            "opportunities", "experiment", "status", str(self.inv), "1", "--status", "cancelled",
        ], expected=1)
        self.assertIn("--reason", err)

    def test_cli_recusa_status_ilegal_e_observacao_antes_de_running(self):
        self._add_experiment()
        _, err = self.run_cli([
            "opportunities", "experiment", "status", str(self.inv), "1", "--status", "running",
        ], expected=1)
        self.assertIn("Transição de estado não permitida", err)
        _, err = self.run_cli([
            "opportunities", "experiment", "observation", "add", str(self.inv), "1",
            "--type", "interview", "--summary", "Ainda não começou.",
        ], expected=1)
        self.assertIn("somente enquanto", err)


if __name__ == "__main__":
    unittest.main()

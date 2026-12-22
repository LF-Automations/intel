import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel import governance
from intel.cli import main
from intel.competitors import store as competitor_store
from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate
from intel.opportunities import store as opportunity_store
from intel.problems import store as problem_store


class TestCliMarketDiscovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "intel.db"
        conn = connect(self.db)
        migrate(conn)
        self.inv = criar(conn, "Pesquisa de mercado")
        cluster_id, _ = problem_store.create_cluster(
            conn, investigation_id=self.inv, label="Captura de faturas",
            statement="Empresas podem perder tempo digitando dados de faturas.",
            context_scope="business_workflow",
        )
        self.opportunity_id, _ = opportunity_store.create_opportunity(
            conn, investigation_id=self.inv, cluster_id=cluster_id,
            title="Automação de entrada de faturas",
            statement="Hipótese de automação de dados de faturas.",
            fields={"buyer_hypothesis": "Pequenas empresas", "geography_hypothesis": "Brasil"},
        )
        conn.close()
        env_patch = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db)}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def run_cli(self, args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        self.assertEqual(code, expected, msg=f"stdout={out.getvalue()} stderr={err.getvalue()}")
        return out.getvalue(), err.getvalue()

    def test_discover_preview_nao_chama_provedor(self):
        with mock.patch("intel.cli_competitors.market_discovery.execute_competitor_discovery") as execute:
            output, _ = self.run_cli([
                "competitors", "discover", str(self.inv), str(self.opportunity_id),
            ])
        execute.assert_not_called()
        self.assertIn("Descoberta automática de concorrentes", output)
        self.assertIn("Consultas de descoberta", output)
        self.assertIn("Prévia apenas", output)
        self.assertIn("pesquisa de perfil", output.lower())

    def test_discover_exige_autorizacao_tavily_e_chave(self):
        output, err = self.run_cli([
            "competitors", "discover", str(self.inv), str(self.opportunity_id),
            "--execute", "--yes",
        ], expected=1)
        self.assertIn("Tavily não autorizado", err)

    def test_discover_pesquisa_perfis_dos_candidatos_em_sequencia(self):
        conn = connect(self.db)
        try:
            governance.set_enabled(conn, "tavily", True)
        finally:
            conn.close()
        candidates = []
        for name, domain in (("Beta", "beta.example"), ("Acme", "acme.example")):
            conn = connect(self.db)
            try:
                candidate = competitor_store.add_competitor(
                    conn, investigation_id=self.inv, name=name, domain=domain,
                    classification="adjacent", confidence=0.2,
                    rationale="Candidato automatizado de teste.",
                )
                candidates.append(candidate["competitor"]["id"])
            finally:
                conn.close()

        discovery_result = {
            "queries_completed": 5,
            "search_run_ids": [1, 2, 3, 4, 5],
            "results": 6,
            "evidence_ids": [10, 11, 12],
            "candidate_ids": list(reversed(candidates)),
            "candidate_rankings": [
                {"competitor_id": candidates[1], "score": 90, "domain": "acme.example"},
                {"competitor_id": candidates[0], "score": 70, "domain": "beta.example"},
            ],
        }
        profile_result = {
            "queries_completed": 5,
            "search_run_ids": [6, 7, 8, 9, 10],
            "results": 4,
            "evidence_ids": [13, 14],
            "fact_ids": [1, 2],
        }
        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": "tvly-test"}), \
             mock.patch(
                 "intel.cli_competitors.market_discovery.execute_competitor_discovery",
                 return_value=discovery_result,
             ) as discover, \
             mock.patch(
                 "intel.cli_competitors.market_discovery.execute_competitor_research",
                 return_value=profile_result,
             ) as research:
            output, _ = self.run_cli([
                "competitors", "discover", str(self.inv), str(self.opportunity_id),
                "--execute", "--yes", "--research-candidates", "2",
            ])
        discover.assert_called_once()
        self.assertEqual(research.call_count, 2)
        self.assertEqual(
            [call.args[2] for call in research.call_args_list],
            list(reversed(candidates)),
        )
        self.assertIn("Pesquisa automática de perfil", output)
        self.assertIn("2 fatos candidatos", output)

    def test_research_candidates_zero_desativa_aprofundamento(self):
        output, _ = self.run_cli([
            "competitors", "discover", str(self.inv), str(self.opportunity_id),
            "--research-candidates", "0",
        ])
        self.assertIn("até 0 candidato(s)", output)
        self.assertIn("Prévia apenas", output)

    def test_reprocessa_imprime_candidato_com_sqlite_row(self):
        conn = connect(self.db)
        try:
            candidate = competitor_store.add_competitor(
                conn, investigation_id=self.inv, name="Fornecedor Real",
                domain="fornecedor.example", classification="adjacent",
                confidence=0.2, rationale="Candidato de teste.",
            )
            competitor_id = candidate["competitor"]["id"]
        finally:
            conn.close()

        summary = {
            "runs_processed": 1, "documents_processed": 1,
            "candidates": [{
                "competitor_id": competitor_id, "name": "Nome sugerido",
                "domain": "fornecedor.example",
                "identity_candidate": "Fornecedor Real",
                "business_flow": "accounts_payable", "page_type": "solution",
                "score": 100,
            }],
            "pages_recorded": 1, "filtered": 0, "missing_evidence": 0,
        }
        with mock.patch(
            "intel.cli_competitors.market_discovery.reprocess_saved_discovery",
            return_value=summary,
        ):
            output, _ = self.run_cli([
                "competitors", "reprocess", str(self.inv), str(self.opportunity_id),
            ])

        self.assertIn(f"#{competitor_id} Fornecedor Real", output)
        self.assertIn("identidade sugerida=Fornecedor Real", output)
        self.assertIn("fluxo=accounts_payable", output)

    def test_reprocessa_resultados_salvos_sem_chamar_provedor(self):
        with mock.patch(
            "intel.cli_competitors.market_discovery.reprocess_saved_discovery",
            return_value={
                "runs_processed": 0, "documents_processed": 0, "candidates": [],
                "pages_recorded": 0, "filtered": 0, "missing_evidence": 0,
            },
        ) as reprocess:
            output, _ = self.run_cli([
                "competitors", "reprocess", str(self.inv), str(self.opportunity_id),
            ])
        reprocess.assert_called_once()
        self.assertIn("nenhuma chamada externa realizada", output)
        self.assertIn("Consultas históricas encontradas: 0", output)


if __name__ == "__main__":
    unittest.main()

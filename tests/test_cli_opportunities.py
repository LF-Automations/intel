import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.cli import main
from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate
from intel.problems import store as problem_store


class TestCliOpportunities(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "intel.db"
        conn = connect(self.db_path)
        migrate(conn)
        self.inv = criar(conn, "Oportunidades CLI")
        self.cluster1, _ = problem_store.create_cluster(
            conn, investigation_id=self.inv, label="Conciliação XRPL",
            statement="Recebedores de XRP podem precisar conciliar transações e faturas.",
            context_scope="business_workflow",
        )
        self.cluster2, _ = problem_store.create_cluster(
            conn, investigation_id=self.inv, label="Entrada de faturas",
            statement="Empresas podem digitar manualmente dados de faturas.",
            context_scope="business_workflow",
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

    def _create(self):
        output, _ = self.run_cli([
            "opportunities", "create", str(self.inv), str(self.cluster1),
            "--title", "Conciliação XRPL", "--statement",
            "Hipótese: automatizar a conciliação de pagamentos XRPL e faturas.",
        ])
        self.assertIn("Oportunidade #1 criada", output)

    def test_fluxo_cli_cria_lista_mostra_edita_e_associa_cluster(self):
        self._create()
        listing, _ = self.run_cli(["opportunities", "list", str(self.inv)])
        self.assertIn("[draft] Conciliação XRPL", listing)
        self.run_cli([
            "opportunities", "cluster", "add", str(self.inv), "1", str(self.cluster2),
            "--relation", "related_problem", "--rationale", "Etapa adjacente do fluxo de faturamento.",
        ])
        self.run_cli([
            "opportunities", "update", str(self.inv), "1",
            "--buyer-hypothesis", "Empresas que recebem pagamentos XRPL.",
            "--solution", "Ferramenta de associação de pagamentos a faturas.",
            "--statement", "Hipótese: reduzir esforço de conciliação XRPL.",
            "--reason", "Refinamento inicial.",
        ])
        detail, _ = self.run_cli(["opportunities", "show", str(self.inv), "1"])
        self.assertIn("Empresas que recebem pagamentos XRPL", detail)
        self.assertIn("Cluster #1 [primary_problem]", detail)
        self.assertIn("Cluster #2 [related_problem]", detail)
        self.assertIn("Esta versão não possui estado 'validated'", detail)
        self.assertIn("updated", detail)

    def test_ready_for_validation_exige_campos_e_nao_e_validacao(self):
        self._create()
        _, err = self.run_cli([
            "opportunities", "status", str(self.inv), "1",
            "--status", "ready_for_validation",
        ], expected=1)
        self.assertIn("Antes de marcar", err)
        self.run_cli([
            "opportunities", "update", str(self.inv), "1",
            "--buyer-hypothesis", "Empresas que recebem XRP e emitem faturas.",
            "--alternatives", "Planilhas e conferência manual.",
            "--solution", "Ferramenta de associação de transações a faturas.",
            "--value-proposition", "Reduzir erros e tempo de conciliação.",
            "--assumptions", "Há volume de transações que justifica automação.",
            "--questions", "Quantas transações por mês? Qual custo atual?",
        ])
        output, _ = self.run_cli([
            "opportunities", "status", str(self.inv), "1",
            "--status", "ready_for_validation",
        ])
        self.assertIn("não significa validação da demanda", output)
        detail, _ = self.run_cli(["opportunities", "show", str(self.inv), "1"])
        self.assertIn("estado: ready_for_validation", detail)

    def test_rejeicao_exige_motivo_e_lista_filtra_encerradas(self):
        self._create()
        _, err = self.run_cli([
            "opportunities", "status", str(self.inv), "1", "--status", "rejected",
        ], expected=1)
        self.assertIn("Informe --reason", err)
        self.run_cli([
            "opportunities", "status", str(self.inv), "1", "--status", "rejected",
            "--reason", "Hipótese sem foco suficiente.",
        ])
        listing, _ = self.run_cli(["opportunities", "list", str(self.inv)])
        self.assertIn("Nenhuma oportunidade", listing)
        closed, _ = self.run_cli(["opportunities", "list", str(self.inv), "--include-closed"])
        self.assertIn("[rejected] Conciliação XRPL", closed)

    def test_alias_singular_e_titulo_padrao_do_cluster(self):
        output, _ = self.run_cli([
            "opportunity", "create", str(self.inv), str(self.cluster1),
            "--statement", "Hipótese ainda em construção.",
        ])
        self.assertIn("Oportunidade #1 criada", output)
        detail, _ = self.run_cli(["opportunity", "show", str(self.inv), "1"])
        self.assertIn("— Conciliação XRPL", detail)


if __name__ == "__main__":
    unittest.main()

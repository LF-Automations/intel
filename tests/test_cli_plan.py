import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.cli import main
from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate


class TestCliPlan(unittest.TestCase):
    def test_preview_exibe_consultas_sem_executar_buscas(self):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = main(["plan", "preview", "Problemas operacionais de pequenas empresas"])
        self.assertEqual(codigo, 0)
        texto = saida.getvalue()
        self.assertIn("PRÉVIA DO PLANO DE PESQUISA", texto)
        self.assertIn("Nenhuma requisição externa foi executada", texto)
        self.assertIn("Financeiro, cobrança e faturamento", texto)
        self.assertIn("amplas: 9 | aprofundamento: 3", texto)
        self.assertIn("Contrato de pesquisa: intel.market_research_plan v1.0", texto)
        self.assertIn("Segmentos reais identificados: nenhum nesta etapa", texto)

    def test_json_e_parseavel(self):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = main(["plan", "preview", "Cobrança para freelancers", "--json"])
        self.assertEqual(codigo, 0)
        payload = json.loads(saida.getvalue())
        self.assertEqual(payload["query_count"], 6)
        self.assertEqual(payload["provider"], "hn_algolia")
        self.assertEqual(payload["providers"], ["hn_algolia", "github_issues", "stackexchange"])
        self.assertEqual(payload["market_research_plan"]["schema"], "intel.market_research_plan")
        self.assertEqual(len(payload["market_research_plan"]["research_dimensions"]), 10)

    def test_previa_de_tema_generico_mostra_lacunas_de_cobertura(self):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = main(["plan", "preview", "Gestão de clínicas veterinárias"])
        self.assertEqual(codigo, 0)
        texto = saida.getvalue()
        self.assertIn("generic_template_only", texto)
        self.assertIn("Dimensões sem cobertura executável suficiente", texto)
        self.assertIn("Segmentos reais identificados: nenhum nesta etapa", texto)

    def test_sources_permite_previa_so_com_github_e_stackexchange(self):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = main([
                "plan", "preview", "AWS orphaned EBS volumes",
                "--sources", "github_issues,stackexchange", "--json",
            ])
        self.assertEqual(codigo, 0)
        payload = json.loads(saida.getvalue())
        self.assertEqual(payload["providers"], ["github_issues", "stackexchange"])
        self.assertEqual(
            {item["provider"] for item in payload["queries"]},
            {"github_issues", "stackexchange"},
        )
        self.assertEqual(payload["query_count"], 4)

    def test_herda_filtro_da_investigacao(self):
        with tempfile.TemporaryDirectory() as temp:
            conn = connect(Path(temp) / "test.db")
            migrate(conn)
            inv_id = criar(
                conn, "Pesquisa 2025", since="2025-01-01",
                until="2025-12-31", date_mode="priority",
            )
            saida = io.StringIO()
            with mock.patch("intel.planner.cli.abrir_banco", return_value=conn), \
                    contextlib.redirect_stdout(saida):
                codigo = main([
                    "plan", "preview", "Pequenas empresas",
                    "--investigation", str(inv_id),
                ])
            self.assertEqual(codigo, 0)
            self.assertIn("2025-01-01 até 2025-12-31 | modo: priority", saida.getvalue())
            self.assertIn("Pesquisa 2025", saida.getvalue())

    def test_parametro_explicitamente_informado_substitui_filtro_da_investigacao(self):
        with tempfile.TemporaryDirectory() as temp:
            conn = connect(Path(temp) / "test.db")
            migrate(conn)
            inv_id = criar(conn, "Pesquisa", since="2024-01-01", date_mode="priority")
            saida = io.StringIO()
            with mock.patch("intel.planner.cli.abrir_banco", return_value=conn), \
                    contextlib.redirect_stdout(saida):
                codigo = main([
                    "plan", "preview", "Pequenas empresas",
                    "--investigation", str(inv_id),
                    "--since", "2025-01-01", "--date-mode", "strict",
                ])
            self.assertEqual(codigo, 0)
            self.assertIn("2025-01-01 até sem fim | modo: strict", saida.getvalue())

    def test_investigacao_inexistente_retorna_erro(self):
        with tempfile.TemporaryDirectory() as temp:
            conn = connect(Path(temp) / "test.db")
            migrate(conn)
            erro = io.StringIO()
            with mock.patch("intel.planner.cli.abrir_banco", return_value=conn), \
                    contextlib.redirect_stderr(erro):
                codigo = main([
                    "plan", "preview", "Pequenas empresas", "--investigation", "999"
                ])
            self.assertEqual(codigo, 1)
            self.assertIn("Investigação não encontrada", erro.getvalue())

    def test_briefing_invalido_retorna_erro(self):
        erro = io.StringIO()
        with contextlib.redirect_stderr(erro):
            codigo = main(["plan", "preview", " "])
        self.assertEqual(codigo, 1)
        self.assertIn("Informe o mercado", erro.getvalue())

    def test_benchmark_cli_e_explicito_sobre_limites(self):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = main(["plan", "benchmark"])
        self.assertEqual(codigo, 0)
        self.assertIn("Casos aprovados: 22/22", saida.getvalue())
        self.assertIn("não mede relevância real", saida.getvalue())


if __name__ == "__main__":
    unittest.main()

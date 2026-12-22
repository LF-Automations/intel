import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.cli import main


class TestCliInvestigation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "teste.db"
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def executar(self, *args):
        saida, erro = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(erro):
            codigo = main(list(args))
        return codigo, saida.getvalue(), erro.getvalue()

    def test_add_e_list(self):
        codigo, saida, _ = self.executar(
            "investigation", "add", "Fiscal QA", "-d", "foco em RTC")
        self.assertEqual(codigo, 0)
        self.assertIn("#1 Fiscal QA", saida)
        codigo, saida, _ = self.executar("investigation", "list")
        self.assertEqual(codigo, 0)
        self.assertIn("Fiscal QA", saida)
        self.assertIn("active", saida)

    def test_list_vazio_orienta_o_usuario(self):
        codigo, saida, _ = self.executar("investigation", "list")
        self.assertEqual(codigo, 0)
        self.assertIn("Nenhuma investigação", saida)

    def test_alias_inv(self):
        codigo, saida, _ = self.executar("inv", "add", "Teste")
        self.assertEqual(codigo, 0)
        self.assertIn("#1 Teste", saida)

    def test_add_duplicado_retorna_erro(self):
        self.executar("inv", "add", "Fiscal")
        codigo, _, erro = self.executar("inv", "add", "fiscal")
        self.assertEqual(codigo, 1)
        self.assertIn("Já existe", erro)

    def test_add_nome_vazio_retorna_erro(self):
        codigo, _, erro = self.executar("inv", "add", "  ")
        self.assertEqual(codigo, 1)
        self.assertIn("vazio", erro)

    def test_show_por_id_e_por_nome(self):
        self.executar("inv", "add", "Backup", "-d", "restore testing")
        for ref in ("1", "backup"):
            codigo, saida, _ = self.executar("inv", "show", ref)
            self.assertEqual(codigo, 0)
            self.assertIn("#1 Backup", saida)
            self.assertIn("restore testing", saida)

    def test_periodo_persistido_e_herdado_por_show(self):
        codigo, _, erro = self.executar(
            "inv", "add", "Mercado", "--since", "2025-01-01",
            "--until", "2025-12-31", "--date-mode", "strict")
        self.assertEqual(codigo, 0, erro)
        codigo, saida, _ = self.executar("inv", "show", "Mercado")
        self.assertEqual(codigo, 0)
        self.assertIn("2025-01-01 até 2025-12-31", saida)
        self.assertIn("Modo temporal: strict", saida)

    def test_atualiza_periodo(self):
        self.executar("inv", "add", "Mercado")
        codigo, _, erro = self.executar(
            "inv", "period", "Mercado", "--since", "2025-01-01", "--mode", "priority")
        self.assertEqual(codigo, 0, erro)
        _, saida, _ = self.executar("inv", "show", "Mercado")
        self.assertIn("2025-01-01 até sem fim", saida)
        self.assertIn("Modo temporal: priority", saida)

    def test_data_invalida_nao_cria_investigacao(self):
        codigo, _, erro = self.executar("inv", "add", "Mercado", "--since", "2025-02-30")
        self.assertEqual(codigo, 1)
        self.assertIn("data inválida", erro)

    def test_show_inexistente_retorna_erro(self):
        codigo, _, erro = self.executar("inv", "show", "42")
        self.assertEqual(codigo, 1)
        self.assertIn("não encontrada", erro)


if __name__ == "__main__":
    unittest.main()

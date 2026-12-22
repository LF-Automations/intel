import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.cli import main


class TestCliProvider(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"INTEL_DB": str(Path(tmp.name) / "teste.db")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("TAVILY_API_KEY", None)
        os.environ.pop("GROQ_API_KEY", None)

    def executar(self, *args):
        saida, erro = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(erro):
            codigo = main(list(args))
        return codigo, saida.getvalue(), erro.getvalue()

    def test_list_mostra_tudo_nao_autorizado(self):
        codigo, saida, _ = self.executar("provider", "list")
        self.assertEqual(codigo, 0)
        self.assertIn("hn_algolia  [não autorizado]", saida)
        self.assertIn("tavily  [não autorizado]", saida)
        self.assertIn("groq_llm  [não autorizado]", saida)
        self.assertIn("AUSENTE (defina GROQ_API_KEY", saida)
        self.assertIn("AUSENTE (defina TAVILY_API_KEY", saida)
        self.assertIn("request/hora: 0 de 600", saida)

    def test_enable_com_yes(self):
        codigo, saida, _ = self.executar("provider", "enable", "hn_algolia", "--yes")
        self.assertEqual(codigo, 0)
        self.assertIn("autorizado", saida)
        _, saida, _ = self.executar("provider", "list")
        self.assertIn("hn_algolia  [AUTORIZADO]", saida)
        self.assertIn("tavily  [não autorizado]", saida)

    def test_enable_pede_confirmacao_e_aceita_o_nome_certo(self):
        with mock.patch("builtins.input", return_value="hn_algolia"):
            codigo, saida, _ = self.executar("provider", "enable", "hn_algolia")
        self.assertEqual(codigo, 0)
        self.assertIn("O que sai do seu computador", saida)
        self.assertIn("A operação autorizada poderá enviar", saida)
        self.assertNotIn("nunca envia arquivos locais, dados pessoais ou ideias privadas", saida)

    def test_enable_groq_exibe_aviso_de_plano_e_cobranca(self):
        with mock.patch("builtins.input", return_value="groq_llm"):
            codigo, saida, _ = self.executar("provider", "enable", "groq_llm")
        self.assertEqual(codigo, 0)
        self.assertIn("Free Plan", saida)
        self.assertIn("Developer", saida)
        self.assertIn("não consegue consultar o plano de cobrança", saida)
        self.assertIn("limite financeiro", saida)

    def test_enable_com_confirmacao_errada_nao_autoriza(self):
        with mock.patch("builtins.input", return_value="sim"):
            codigo, _, erro = self.executar("provider", "enable", "hn_algolia")
        self.assertEqual(codigo, 1)
        self.assertIn("Não autorizado", erro)
        _, saida, _ = self.executar("provider", "list")
        self.assertIn("hn_algolia  [não autorizado]", saida)

    def test_enable_sem_terminal_interativo_nao_autoriza(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            codigo, _, _ = self.executar("provider", "enable", "hn_algolia")
        self.assertEqual(codigo, 1)

    def test_enable_avisa_quando_falta_a_chave(self):
        _, saida, _ = self.executar("provider", "enable", "tavily", "--yes")
        self.assertIn("defina TAVILY_API_KEY", saida)
        _, saida, _ = self.executar("provider", "enable", "groq_llm", "--yes")
        self.assertIn("defina GROQ_API_KEY", saida)

    def test_disable(self):
        self.executar("provider", "enable", "hn_algolia", "--yes")
        codigo, _, _ = self.executar("provider", "disable", "hn_algolia")
        self.assertEqual(codigo, 0)
        _, saida, _ = self.executar("provider", "list")
        self.assertIn("hn_algolia  [não autorizado]", saida)

    def test_provedor_desconhecido(self):
        for acao in ("enable", "disable"):
            codigo, _, erro = self.executar("provider", acao, "cerebras")
            self.assertEqual(codigo, 1)
            self.assertIn("desconhecido", erro)

    def test_list_nunca_imprime_o_valor_da_chave(self):
        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": "segredo-12345"}):
            _, saida, erro = self.executar("provider", "list")
        self.assertIn("definida em TAVILY_API_KEY", saida)
        self.assertNotIn("segredo-12345", saida + erro)


if __name__ == "__main__":
    unittest.main()

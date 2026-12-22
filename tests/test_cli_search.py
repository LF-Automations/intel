import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest import mock

from intel.cli import main
from intel.safehttp import HttpError, HttpStatusError
from tests.test_hn_search import RESPOSTA


class TestCliSearch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(Path(tmp.name) / "teste.db")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def executar(self, *args):
        saida, erro = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(erro):
            codigo = main(list(args))
        return codigo, saida.getvalue(), erro.getvalue()

    def autorizar(self):
        self.executar("provider", "enable", "hn_algolia", "--yes")

    def test_sem_autorizacao_nao_chama_a_rede(self):
        with mock.patch("intel.safehttp.get_json") as rede:
            codigo, _, erro = self.executar("search", "hn", "invoicing")
        self.assertEqual(codigo, 1)
        self.assertIn("não está autorizado", erro)
        rede.assert_not_called()

    def test_busca_mostra_salva_e_lista(self):
        self.autorizar()
        with mock.patch("intel.safehttp.get_json", return_value=RESPOSTA) as rede:
            codigo, saida, _ = self.executar("search", "hn", "small business invoicing")
        self.assertEqual(codigo, 0)
        rede.assert_called_once()
        self.assertIn("[1] story", saida)
        self.assertIn("[2] comment", saida)
        self.assertIn("We use spreadsheets.", saida)
        self.assertIn("https://news.ycombinator.com/item?id=456  ->  https://example.com/post", saida)
        self.assertIn("2 resultados únicos recebidos de 42 informados", saida)
        self.assertIn("Salvo como busca #1", saida)
        self.assertIn("Cota local (hn_algolia, request/hora): 1 de 600.", saida)
        _, saida, _ = self.executar("search", "runs")
        self.assertIn('#1', saida)
        self.assertIn('"small business invoicing"', saida)
        self.assertIn("(2 salvos de 42)", saida)
        codigo, saida, _ = self.executar("search", "show", "1")
        self.assertEqual(codigo, 0)
        self.assertIn("Ask HN: How do you handle invoicing?", saida)
        self.assertIn("Triagem heurística:", saida)

    def test_no_save(self):
        self.autorizar()
        with mock.patch("intel.safehttp.get_json", return_value=RESPOSTA):
            _, saida, _ = self.executar("search", "hn", "x", "--no-save")
        self.assertIn("Não salvo", saida)
        _, saida, _ = self.executar("search", "runs")
        self.assertIn("Nenhuma busca salva", saida)

    def test_associa_a_investigacao(self):
        self.autorizar()
        self.executar("inv", "add", "Fiscal QA")
        with mock.patch("intel.safehttp.get_json", return_value=RESPOSTA):
            codigo, _, _ = self.executar("search", "hn", "x", "--investigation", "fiscal qa")
        self.assertEqual(codigo, 0)
        codigo, _, erro = self.executar("search", "hn", "x", "--investigation", "nao-existe")
        self.assertEqual(codigo, 1)
        self.assertIn("Investigação não encontrada", erro)

    def test_erro_de_rede_nao_salva_mas_a_cota_ja_foi_gasta(self):
        self.autorizar()
        with mock.patch("intel.safehttp.get_json", side_effect=HttpError("rede caiu")):
            codigo, _, erro = self.executar("search", "hn", "x")
        self.assertEqual(codigo, 1)
        self.assertIn("Falha na busca", erro)
        _, saida, _ = self.executar("provider", "list")
        self.assertIn("request/hora: 1 de 600", saida)
        _, saida, _ = self.executar("search", "runs")
        self.assertIn("Nenhuma busca salva", saida)

    def test_http_429_interrompe_com_mensagem_clara(self):
        self.autorizar()
        with mock.patch("intel.safehttp.get_json", side_effect=HttpStatusError(429, "u")):
            codigo, _, erro = self.executar("search", "hn", "x")
        self.assertEqual(codigo, 1)
        self.assertIn("HTTP 429", erro)
        self.assertIn("Interrompi", erro)

    def test_entradas_invalidas(self):
        self.autorizar()
        with mock.patch("intel.safehttp.get_json") as rede:
            codigo, _, erro = self.executar("search", "hn", "   ")
            self.assertEqual(codigo, 1)
            self.assertIn("vazia", erro)
            codigo, _, erro = self.executar("search", "hn", "x", "--limit", "999")
            self.assertEqual(codigo, 1)
        rede.assert_not_called()
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                main(["search", "hn", "x", "--tags", "xyz"])

    def test_busca_herda_periodo_da_investigacao(self):
        self.autorizar()
        self.executar("inv", "add", "Mercado", "--since", "2025-01-01", "--until", "2026-11-11")
        with mock.patch("intel.safehttp.get_json", return_value=RESPOSTA) as rede:
            codigo, saida, erro = self.executar(
                "search", "hn", "invoicing", "--investigation", "Mercado", "--page", "2")
        self.assertEqual(codigo, 0, erro)
        query = parse_qs(urlsplit(rede.call_args.args[0]).query)
        self.assertIn("created_at_i>=", query["numericFilters"][0])
        self.assertIn("created_at_i<=", query["numericFilters"][0])
        self.assertEqual(query["page"], ["2"])
        self.assertIn("2025-01-01 até 2026-11-11", saida)

    def test_saida_sanitiza_sequencias_ansi_de_resultados(self):
        self.autorizar()
        resposta = {"hits": [{"objectID": "666", "_tags": ["story"],
                              "title": "\x1b[31mTEXTO\x1b[0m", "created_at_i": 1791700000}],
                    "nbHits": 1}
        with mock.patch("intel.safehttp.get_json", return_value=resposta):
            codigo, saida, erro = self.executar("search", "hn", "x")
        self.assertEqual(codigo, 0, erro)
        self.assertIn("TEXTO", saida)
        self.assertNotIn("\x1b", saida)

    def test_show_inexistente(self):
        codigo, _, erro = self.executar("search", "show", "42")
        self.assertEqual(codigo, 1)
        self.assertIn("não encontrada", erro)


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel import governance, investigations, tavily_search
from intel.db import connect
from intel.migrations import migrate
from intel.safehttp import HttpStatusError


class TestTavilySearch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = investigations.criar(self.conn, "Pesquisa concorrencial")
        self.environ = {"TAVILY_API_KEY": "tvly-test"}

    def enable(self):
        governance.set_enabled(self.conn, "tavily", True)

    def payload_response(self):
        return {
            "results": [
                {
                    "title": "Acme Invoice Automation",
                    "url": "https://www.acme.example/product/invoices#features",
                    "content": "Acme provides invoice automation software for small businesses.",
                    "score": 0.87,
                    "published_date": "2026-10-20",
                },
                {
                    "title": "Duplicate result",
                    "url": "https://www.acme.example/product/invoices#other",
                    "content": "Same page with a different fragment.",
                    "score": 0.5,
                },
                {
                    "title": "Unsafe URL",
                    "url": "http://localhost/private",
                    "content": "Should be dropped.",
                    "score": 0.9,
                },
            ],
            "usage": {"credits": 1},
        }

    def test_build_payload_usa_busca_basic_sem_extrair_paginas(self):
        payload = tavily_search.build_payload("invoice automation", limit=6)
        self.assertEqual(payload["search_depth"], "basic")
        self.assertEqual(payload["max_results"], 6)
        self.assertFalse(payload["include_answer"])
        self.assertFalse(payload["include_raw_content"])
        self.assertFalse(payload["include_images"])

    def test_search_exige_consentimento_antes_de_chamar_api(self):
        fetch = mock.Mock()
        with self.assertRaises(governance.ProviderNotAuthorized):
            tavily_search.search(
                self.conn, "invoice software", investigation_id=self.inv,
                fetch=fetch, environ=self.environ,
            )
        fetch.assert_not_called()

    def test_search_exige_chave_antes_de_chamar_api(self):
        self.enable()
        fetch = mock.Mock()
        with self.assertRaises(governance.MissingApiKey):
            tavily_search.search(
                self.conn, "invoice software", investigation_id=self.inv,
                fetch=fetch, environ={},
            )
        fetch.assert_not_called()

    def test_search_normaliza_resultados_e_registra_credito(self):
        self.enable()
        captured = {}

        def fake_fetch(url, payload, headers):
            captured.update({"url": url, "payload": payload, "headers": headers})
            return self.payload_response()

        result = tavily_search.search(
            self.conn, "invoice automation", limit=4, investigation_id=self.inv,
            fetch=fake_fetch, environ=self.environ,
        )
        self.assertEqual(captured["url"], tavily_search.API_URL)
        self.assertEqual(captured["headers"]["Authorization"], "Bearer tvly-test")
        self.assertEqual(result.provider, "tavily")
        self.assertEqual(len(result.hits), 1)
        self.assertEqual(result.hits[0].score, 87)
        self.assertEqual(result.hits[0].published_at, "2026-10-20T00:00:00Z")
        self.assertEqual(result.diagnostics["invalid_items"], 1)
        self.assertEqual(result.diagnostics["duplicates_in_page"], 1)
        self.assertEqual(governance.used(self.conn, "tavily", "credit", "month"), 1)

    def test_search_429_persiste_cooldown(self):
        self.enable()
        error = HttpStatusError(429, tavily_search.API_URL, {"Retry-After": "90"})
        with self.assertRaisesRegex(tavily_search.TavilySearchError, "HTTP 429"):
            tavily_search.search(
                self.conn, "invoice software", investigation_id=self.inv,
                fetch=mock.Mock(side_effect=error), environ=self.environ,
            )
        self.assertGreater(governance.cooldown_remaining(self.conn, "tavily"), 0)

    def test_url_http_local_e_credenciais_sao_rejeitadas(self):
        result = tavily_search.parse_response({"results": [
            {"title": "Local", "url": "https://127.0.0.1/a", "content": "x"},
            {"title": "Credencial", "url": "https://user:pass@example.com/", "content": "x"},
        ]}, "safe urls")
        self.assertEqual(result.hits, ())
        self.assertEqual(result.diagnostics["invalid_items"], 2)


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from intel import governance, hn_search
from intel.db import connect
from intel.governance import ProviderNotAuthorized, QuotaExceeded
from intel.hn_search import SearchError, parse_hit, search
from intel.migrations import migrate
from intel.safehttp import HttpError


def epoca(*partes):
    return int(datetime(*partes, tzinfo=timezone.utc).timestamp())


HISTORIA = {
    "objectID": "123", "_tags": ["story", "author_alice", "story_123", "ask_hn"],
    "title": "Ask HN: How do you handle invoicing?", "url": None,
    "story_text": "<p>I run a small shop &amp; need a simple tool",
    "author": "alice", "points": 57, "num_comments": 12,
    "created_at": "2026-03-02T10:11:12.000Z", "created_at_i": epoca(2026, 3, 2, 10, 11, 12),
}
COMENTARIO = {
    "objectID": "456", "_tags": ["comment", "author_bob", "story_123"],
    "comment_text": "We use spreadsheets.<p>It is painful &#x27;really&#x27;",
    "story_title": "Ask HN: How do you handle invoicing?",
    "story_url": "https://example.com/post", "story_id": 123,
    "author": "bob", "points": None,
    "created_at": "2026-03-02T11:00:00.000Z", "created_at_i": epoca(2026, 3, 2, 11, 0, 0),
}
RESPOSTA = {"hits": [HISTORIA, COMENTARIO, {"sem": "id"}, "lixo"], "nbHits": 42, "page": 0}


class TestParse(unittest.TestCase):
    def test_historia(self):
        h = parse_hit(HISTORIA)
        self.assertEqual((h.external_id, h.kind, h.author, h.score), ("123", "story", "alice", 57))
        self.assertEqual(h.url, "https://news.ycombinator.com/item?id=123")
        self.assertIsNone(h.target_url)
        self.assertEqual(h.text, "I run a small shop & need a simple tool")
        self.assertEqual(h.published_at, "2026-03-02T10:11:12Z")

    def test_data_iso_com_fuso_e_normalizada_para_utc(self):
        h = parse_hit({"objectID": "99", "_tags": ["story"],
                       "created_at": "2026-03-02T13:11:12+03:00"})
        self.assertEqual(h.published_at, "2026-03-02T10:11:12Z")

    def test_data_iso_invalida_permanece_desconhecida(self):
        h = parse_hit({"objectID": "99", "_tags": ["story"],
                       "created_at": "2026-99-99T13:11:12Z"})
        self.assertIsNone(h.published_at)

    def test_comentario(self):
        h = parse_hit(COMENTARIO)
        self.assertEqual(h.kind, "comment")
        self.assertEqual(h.title, "Ask HN: How do you handle invoicing?")
        self.assertEqual(h.target_url, "https://example.com/post")
        self.assertEqual(h.text, "We use spreadsheets.\n\nIt is painful 'really'")
        self.assertIsNone(h.score)

    def test_descarta_o_que_nao_e_resultado(self):
        self.assertIsNone(parse_hit({"sem": "id"}))
        self.assertIsNone(parse_hit("lixo"))
        self.assertIsNone(parse_hit(None))

    def test_so_aceita_link_externo_http(self):
        h = parse_hit({"objectID": "1", "_tags": ["story"], "url": "javascript:alert(1)"})
        self.assertIsNone(h.target_url)
        h = parse_hit({"objectID": "1", "_tags": ["story"], "url": "https://ok.com/a"})
        self.assertEqual(h.target_url, "https://ok.com/a")

    def test_campos_de_tipo_errado_nao_quebram(self):
        h = parse_hit({"objectID": 7, "_tags": "x", "title": 5, "points": "9", "created_at_i": True})
        self.assertEqual((h.external_id, h.kind, h.title, h.score), ("7", "other", "", None))
        self.assertIsNone(h.published_at)


class TestUrl(unittest.TestCase):
    def test_montagem_e_codificacao(self):
        url = hn_search.build_url("invoicing & tax", "both", 20)
        partes = urlsplit(url)
        self.assertEqual((partes.scheme, partes.netloc, partes.path),
                         ("https", "hn.algolia.com", "/api/v1/search"))
        q = parse_qs(partes.query)
        self.assertEqual(q["query"], ["invoicing & tax"])
        self.assertEqual(q["tags"], ["(story,comment)"])
        self.assertEqual(q["hitsPerPage"], ["20"])

    def test_entradas_invalidas(self):
        for tags, limite in (("xyz", 20), ("both", 0), ("both", 51), ("both", True), ("both", "5")):
            with self.assertRaises(SearchError):
                hn_search.build_url("x", tags, limite)

    def test_validar_consulta(self):
        self.assertEqual(hn_search.validar_consulta("  a   b\n c "), "a b c")
        for ruim in ("", "   ", None, "x" * 201, "teste\x1b[31mvermelho"):
            with self.assertRaises(SearchError):
                hn_search.validar_consulta(ruim)

    def test_paginacao(self):
        url = hn_search.build_url("invoicing", "both", 20, page=3)
        self.assertEqual(parse_qs(urlsplit(url).query)["page"], ["3"])
        with self.assertRaises(SearchError):
            hn_search.build_url("invoicing", "both", 20, page=-1)

    def test_filtro_temporal_strict_vai_para_a_api(self):
        url = hn_search.build_url("payments", "both", 20, since="2025-01-01",
                                  until="2025-12-31", date_mode="strict")
        filtros = parse_qs(urlsplit(url).query)["numericFilters"][0]
        self.assertIn("created_at_i>=", filtros)
        self.assertIn("created_at_i<=", filtros)

    def test_modo_priority_nao_aplica_filtro_na_api(self):
        url = hn_search.build_url("payments", "both", 20, since="2025-01-01",
                                  date_mode="priority")
        self.assertNotIn("numericFilters", parse_qs(urlsplit(url).query))

    def test_faixa_temporal_invalida_e_recusada(self):
        for kwargs in ({"since": "2025-02-30"},
                       {"since": "2026-01-01", "until": "2025-01-01"}):
            with self.assertRaises(SearchError):
                hn_search.build_url("x", "both", 10, **kwargs)

    def test_politica_so_fala_com_o_host_da_api(self):
        p = hn_search.POLICY
        self.assertEqual(p.allowed_hosts, frozenset({"hn.algolia.com"}))
        self.assertEqual((p.allowed_schemes, p.allowed_ports, p.max_redirects), (("https",), (443,), 0))
        self.assertFalse(p.allow_private_ips)


class BancoComSchema(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "teste.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)

    def usado(self):
        return governance.used(self.conn, "hn_algolia", "request", "hour")


class TestBusca(BancoComSchema):
    def test_sem_autorizacao_nao_faz_requisicao(self):
        falso = mock.Mock(return_value=RESPOSTA)
        with self.assertRaises(ProviderNotAuthorized):
            search(self.conn, "invoicing", fetch=falso)
        falso.assert_not_called()
        self.assertEqual(self.usado(), 0)

    def test_busca_autorizada_normaliza_e_gasta_uma_requisicao(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        falso = mock.Mock(return_value=RESPOSTA)
        r = search(self.conn, "  small   business invoicing ", tags="comment", limit=5, fetch=falso)
        self.assertEqual((r.provider, r.query, r.total), ("hn_algolia", "small business invoicing", 42))
        self.assertEqual([h.external_id for h in r.hits], ["123", "456"])
        self.assertEqual(r.params, {"tags": "comment", "limit": 5})
        self.assertEqual(r.diagnostics, {
            "raw_items_received": 4,
            "valid_items": 2,
            "invalid_items": 2,
            "duplicates_in_page": 0,
            "temporal_drops": 0,
            "unique_items_returned": 2,
        })
        url, politica = falso.call_args.args
        self.assertTrue(url.startswith("https://hn.algolia.com/api/v1/search?"))
        self.assertIs(politica, hn_search.POLICY)
        self.assertEqual(self.usado(), 1)

    def test_a_cota_e_gasta_antes_da_requisicao_mesmo_se_ela_falhar(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        falso = mock.Mock(side_effect=HttpError("rede caiu"))
        with self.assertRaises(HttpError):
            search(self.conn, "x", fetch=falso)
        self.assertEqual(self.usado(), 1)

    def test_cota_esgotada_interrompe_sem_requisicao(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        governance.authorize(self.conn, "hn_algolia", {"request": 600})
        falso = mock.Mock(return_value=RESPOSTA)
        with self.assertRaises(QuotaExceeded):
            search(self.conn, "x", fetch=falso)
        falso.assert_not_called()

    def test_entrada_invalida_nao_gasta_cota(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        falso = mock.Mock(return_value=RESPOSTA)
        for args in (("",), ("x", "xyz"), ("x", "both", 99)):
            with self.assertRaises(SearchError):
                search(self.conn, *args[:1], **dict(zip(("tags", "limit"), args[1:])), fetch=falso)
        falso.assert_not_called()
        self.assertEqual(self.usado(), 0)

    def test_resposta_inesperada(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        for ruim in ({"nada": 1}, [], "texto", {"hits": "x"}):
            with self.assertRaises(SearchError):
                search(self.conn, "x", fetch=mock.Mock(return_value=ruim))

    def test_strict_exclui_documentos_sem_data_ou_fora_do_periodo(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        resposta = {"hits": [HISTORIA,
                              {"objectID": "antigo", "_tags": ["story"],
                               "created_at_i": epoca(2024, 12, 31)},
                              {"objectID": "sem-data", "_tags": ["story"]}],
                    "nbHits": 3}
        r = search(self.conn, "x", since="2025-01-01", fetch=mock.Mock(return_value=resposta))
        self.assertEqual([h.external_id for h in r.hits], ["123"])
        self.assertEqual(r.params["since"], "2025-01-01")
        self.assertEqual(r.diagnostics["temporal_drops"], 2)
        self.assertEqual(r.diagnostics["unique_items_returned"], 1)

    def test_metricas_contam_invalidos_e_duplicacoes_na_pagina(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        resposta = {"hits": [HISTORIA, HISTORIA, {"sem": "id"}, COMENTARIO], "nbHits": 3}
        r = search(self.conn, "invoicing", fetch=mock.Mock(return_value=resposta))
        self.assertEqual([h.external_id for h in r.hits], ["123", "456"])
        self.assertEqual(r.diagnostics["raw_items_received"], 4)
        self.assertEqual(r.diagnostics["valid_items"], 3)
        self.assertEqual(r.diagnostics["invalid_items"], 1)
        self.assertEqual(r.diagnostics["duplicates_in_page"], 1)
        self.assertEqual(r.diagnostics["unique_items_returned"], 2)

    def test_priority_preserva_documentos_antigos_e_sem_data(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        resposta = {"hits": [{"objectID": "antigo", "_tags": ["story"],
                              "created_at_i": epoca(2024, 12, 31)},
                             {"objectID": "sem-data", "_tags": ["story"]}],
                    "nbHits": 2}
        r = search(self.conn, "x", since="2025-01-01", date_mode="priority",
                   fetch=mock.Mock(return_value=resposta))
        self.assertEqual([h.external_id for h in r.hits], ["antigo", "sem-data"])

    def test_total_ausente_usa_quantidade_de_resultados(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        r = search(self.conn, "x", fetch=mock.Mock(return_value={"hits": [HISTORIA]}))
        self.assertEqual(r.total, 1)


if __name__ == "__main__":
    unittest.main()

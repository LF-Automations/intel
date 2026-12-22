import tempfile
import unittest
from pathlib import Path

from intel import analyzer, investigations, search_store
from intel.db import connect
from intel.manual_import import ManualImportError, import_text_document
from intel.migrations import migrate


class TestManualImport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.conn = connect(self.root / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = investigations.criar(self.conn, "Concorrentes SaaS")
        self.text_path = self.root / "pagina.txt"
        self.text_path.write_text(
            "Alpha Cloud offers resource auditing. We built this product for MSPs. "
            "Manual setup is frustrating for customers. Pricing starts at 99 BRL per month.",
            encoding="utf-8"
        )

    def test_importa_texto_publico_sem_rede_e_preserva_fonte(self):
        result = import_text_document(
            self.conn, investigation_id=self.inv,
            title="Alpha Cloud — Pricing", url="https://www.alpha.example/pricing#plans",
            text_file=self.text_path, published_at="2026-11-10",
        )
        doc = result["document"]
        self.assertEqual(doc["url"], "https://alpha.example/pricing")
        self.assertEqual(doc["source_name"], "alpha.example")
        self.assertEqual(len(doc["content_hash"]), 64)
        self.assertEqual(result["content_bytes"], len(self.text_path.read_bytes()))
        run, hits = search_store.get_run(self.conn, result["run_id"])
        self.assertEqual(run["provider"], "manual_import")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["kind"], "manual_document")
        self.assertEqual(search_store.count_unique_documents(self.conn, investigation_id=self.inv), 1)

    def test_reimportacao_igual_deduplica_documento_mas_preserva_ocorrencias(self):
        kwargs = dict(
            investigation_id=self.inv, title="Alpha Cloud", url="alpha.example/pricing",
            text_file=self.text_path,
        )
        first = import_text_document(self.conn, **kwargs)
        second = import_text_document(self.conn, **kwargs)
        self.assertEqual(first["document"]["id"], second["document"]["id"])
        self.assertEqual(search_store.count_unique_documents(self.conn, investigation_id=self.inv), 1)
        total_hits = self.conn.execute("SELECT count(*) FROM search_hit").fetchone()[0]
        self.assertEqual(total_hits, 2)

    def test_conteudo_alterado_cria_versao_distinta_do_documento(self):
        kwargs = dict(
            investigation_id=self.inv, title="Alpha Cloud", url="alpha.example/pricing",
            text_file=self.text_path,
        )
        first = import_text_document(self.conn, **kwargs)
        self.text_path.write_text("Alpha Cloud pricing updated to 129 BRL monthly.", encoding="utf-8")
        second = import_text_document(self.conn, **kwargs)
        self.assertNotEqual(first["document"]["id"], second["document"]["id"])
        self.assertEqual(search_store.count_unique_documents(self.conn, investigation_id=self.inv), 2)

    def test_rejeita_url_arquivo_data_e_tamanho_invalidos(self):
        base = dict(
            investigation_id=self.inv, title="Alpha", url="https://alpha.example",
            text_file=self.text_path,
        )
        with self.assertRaises(ManualImportError):
            import_text_document(self.conn, **{**base, "url": "file:///etc/passwd"})
        with self.assertRaises(ManualImportError):
            import_text_document(self.conn, **{**base, "published_at": "2026-02-30"})
        with self.assertRaises(ManualImportError):
            import_text_document(self.conn, **{**base, "investigation_id": 999})
        huge = self.root / "huge.txt"
        huge.write_bytes(b"a" * (256 * 1024 + 1))
        with self.assertRaises(ManualImportError):
            import_text_document(self.conn, **{**base, "text_file": huge})

    def test_analisador_nao_classifica_importacao_manual_com_limitacao_do_hn(self):
        import_text_document(
            self.conn, investigation_id=self.inv, title="Alpha Cloud",
            url="https://alpha.example", text_file=self.text_path,
        )
        result = analyzer.analyze_investigation(self.conn, self.inv)
        evidence = analyzer.list_investigation_evidence(self.conn, self.inv)
        self.assertGreater(result["evidence_created"], 0)
        self.assertTrue(any("importado manualmente" in row["limitations"].lower() for row in evidence))
        self.assertFalse(any("Hacker News" in row["limitations"] for row in evidence))


if __name__ == "__main__":
    unittest.main()

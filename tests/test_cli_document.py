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
from intel.search_store import count_unique_documents


class TestCliDocument(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "intel.db"
        conn = connect(self.db)
        migrate(conn)
        self.inv = criar(conn, "Importação manual")
        conn.close()
        self.text_file = self.root / "pagina.txt"
        self.text_file.write_text("A plataforma atende equipes MSP e cobra por recurso.", encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_document_add_importa_sem_rede_e_mostra_limites(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main([
                "document", "add", str(self.inv), "--title", "Página de preços",
                "--url", "https://produto.example/pricing", "--text-file", str(self.text_file),
                "--published-at", "2026-11-10",
            ])
        self.assertEqual(code, 0)
        self.assertIn("Importação local", output.getvalue())
        self.assertIn("nenhuma requisição externa", output.getvalue())
        conn = connect(self.db)
        try:
            self.assertEqual(count_unique_documents(conn, investigation_id=self.inv), 1)
            row = conn.execute("SELECT provider, url FROM search_document").fetchone()
            self.assertEqual(row["provider"], "manual_import")
            self.assertEqual(row["url"], "https://produto.example/pricing")
        finally:
            conn.close()

    def test_document_add_recusa_esquema_nao_http(self):
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            code = main([
                "document", "add", str(self.inv), "--title", "Página",
                "--url", "file:///etc/passwd", "--text-file", str(self.text_file),
            ])
        self.assertEqual(code, 1)
        self.assertIn("URL", error.getvalue())


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.cli import main
from intel.migrations import MIGRATIONS


class TestCliDb(unittest.TestCase):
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

    def test_db_init_cria_banco_e_aplica_migracoes(self):
        codigo, saida, _ = self.executar("db", "init")
        self.assertEqual(codigo, 0)
        self.assertTrue(self.db.exists())
        self.assertIn(f"versão {len(MIGRATIONS)}", saida)

    def test_db_init_repetido_nao_falha(self):
        self.executar("db", "init")
        codigo, _, _ = self.executar("db", "init")
        self.assertEqual(codigo, 0)

    def test_db_info_sem_banco_retorna_erro_e_nao_cria_arquivo(self):
        codigo, _, erro = self.executar("db", "info")
        self.assertEqual(codigo, 1)
        self.assertIn("db init", erro)
        self.assertFalse(self.db.exists())

    def test_db_info_lista_tabelas(self):
        self.executar("db", "init")
        codigo, saida, _ = self.executar("db", "info")
        self.assertEqual(codigo, 0)
        self.assertIn("investigation", saida)


if __name__ == "__main__":
    unittest.main()

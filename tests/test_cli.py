import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path

from intel import __version__
from intel.cli import main

ROOT = Path(__file__).resolve().parent.parent


class TestCli(unittest.TestCase):
    def test_version_imprime_e_sai_com_zero(self):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida), self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(__version__, saida.getvalue())

    def test_sem_argumentos_mostra_ajuda(self):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            codigo = main([])
        self.assertEqual(codigo, 0)
        self.assertIn("--version", saida.getvalue())

    def test_execucao_como_modulo(self):
        r = subprocess.run(
            [sys.executable, "-m", "intel", "--version"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(r.returncode, 0)
        self.assertIn(__version__, r.stdout)


if __name__ == "__main__":
    unittest.main()

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "exportar_contexto.py"


class TestExportarContexto(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.output = self.root / "contexto.txt"
        self.git("init", "-q")
        (self.repo / "intel").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "AGENTS.md").write_text("Instruções\n", encoding="utf-8")
        self.code = self.repo / "intel" / "core.py"
        self.code.write_text("linha1\nlinha2\nlinha3\n", encoding="utf-8")
        (self.repo / "tests" / "test_core.py").write_text("# teste\n", encoding="utf-8")
        (self.repo / "intel" / "private.db").write_bytes(b"dados privados")
        (self.repo / "intel" / ".env").write_text("CHAVE=privada\n", encoding="utf-8")
        (self.repo / "intel" / "link.py").symlink_to(self.code)
        (self.repo / "intel" / "binary.py").write_bytes(b"\x00\xff")
        self.git("add", "-f", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def run_export(self, *args, output=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo), "--task", "Revisar contrato",
             "--output", str(output or self.output), *args],
            capture_output=True, text=True, timeout=15,
        )

    def rejected(self, *args, output=None):
        result = self.run_export(*args, output=output)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse((output or self.output).exists())

    def test_exporta_commit_regras_codigo_e_teste(self):
        result = self.run_export("--file", "intel/core.py", "--file", "tests/test_core.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.output.read_text(encoding="utf-8")
        self.assertIn(self.git("rev-parse", "HEAD"), text)
        self.assertIn("Instruções", text)
        self.assertIn("Revisar contrato", text)
        self.assertIn("     3 | linha3", text)
        self.assertIn("# teste", text)
        self.assertIn(hashlib.sha256(self.code.read_bytes()).hexdigest(), text)
        self.assertNotIn("dados privados", text)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_recortes_inclusivos(self):
        result = self.run_export("--slice", "intel/core.py:2:2")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.output.read_text(encoding="utf-8")
        self.assertIn("Linhas: 2-2 de 3", text)
        self.assertIn("     2 | linha2", text)
        self.assertNotIn("linha1", text)
        self.assertNotIn("linha3", text)

    def test_rejeita_caminhos_e_formatos(self):
        for name in ("../fora.py", "intel/../AGENTS.md", str(self.code), "intel/private.db",
                     "intel/.env", "intel/link.py", "intel/binary.py", "intel/*.py", "intel/faltante.py"):
            with self.subTest(name=name):
                self.rejected("--file", name)

    def test_rejeita_intervalos_invalidos_e_duplicatas(self):
        for value in ("intel/core.py:0:1", "intel/core.py:3:1", "intel/core.py:1:4"):
            with self.subTest(value=value):
                self.rejected("--slice", value)
        self.rejected("--file", "intel/core.py", "--file", "intel/core.py")
        self.rejected("--file", "intel/core.py", "--slice", "intel/core.py:1:2")

    def test_limite_sem_arquivo_parcial(self):
        self.rejected("--file", "intel/core.py", "--max-bytes", "100")

    def test_nao_sobrescreve(self):
        self.output.write_text("original", encoding="utf-8")
        result = self.run_export("--file", "intel/core.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "original")

    def test_rejeita_arvore_suja(self):
        self.code.write_text("alterado", encoding="utf-8")
        self.rejected("--file", "intel/core.py")

    def test_rejeita_saida_no_repo(self):
        self.rejected("--file", "intel/core.py", output=self.repo / "pacote.txt")


if __name__ == "__main__":
    unittest.main()

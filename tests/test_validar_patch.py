import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.validar_patch import test_env

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validar_patch.py"


class TestValidador(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "__init__.py").touch()
        self.test_file = self.repo / "tests" / "test_demo.py"
        self.test_file.write_text(
            "import os, unittest\n"
            "class TestDemo(unittest.TestCase):\n"
            "    def test_env(self):\n"
            "        self.assertNotIn('GROQ_API_KEY', os.environ)\n"
            "        self.assertNotIn('TAVILY_API_KEY', os.environ)\n"
            "        self.assertTrue(os.environ['INTEL_DB'].startswith(os.environ['HOME']))\n",
            encoding="utf-8")
        self.original = self.test_file.read_bytes()
        self.git("add", ".")
        self.git("-c", "user.name=Teste", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
        self.head = self.git("rev-parse", "HEAD")
        self.patch = self.root / "change.patch"

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-C", str(self.repo), *args])

    def make_patch(self, addition):
        self.test_file.write_bytes(self.original + addition)
        self.patch.write_bytes(self.git("diff", "--binary", "HEAD"))
        self.test_file.write_bytes(self.original)

    def execute(self, allowed="tests/test_demo.py", *extra):
        env = dict(os.environ, GROQ_API_KEY="fake", TAVILY_API_KEY="fake")
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.patch), "--repo", str(self.repo),
             "--output-dir", str(self.root / "logs"), "--allow", allowed, *extra],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertEqual(self.test_file.read_bytes(), self.original)
        return result

    def report(self):
        paths = list((self.root / "logs").glob("*/resultado.json"))
        self.assertEqual(len(paths), 1)
        self.assertFalse((paths[0].parent / "projeto").exists())
        return json.loads(paths[0].read_text())

    def test_valid_patch(self):
        self.make_patch(b"    def test_new(self):\n        self.assertTrue(True)\n")
        result = self.execute("tests/test_demo.py", "--test", "tests.test_demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.report()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["tests"]["baseline"]["tests"], 1)
        self.assertEqual(report["tests"]["specific"]["tests"], 2)
        self.assertEqual(report["tests"]["full"]["tests"], 2)
        self.assertTrue(report["worktree_removed"])

    def test_scope_rejected(self):
        self.make_patch(b"    def test_new(self):\n        self.assertTrue(True)\n")
        result = self.execute("other.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("full", self.report()["tests"])

    def test_regression_rejected(self):
        self.make_patch(b"    def test_new(self):\n        self.fail('regression')\n")
        result = self.execute()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.report()["status"], "failed")

    def test_wrong_hash_rejected(self):
        self.make_patch(b"    def test_new(self):\n        pass\n")
        result = self.execute("tests/test_demo.py", "--sha256", "0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "logs").exists())

    def test_environment_allowlist(self):
        env = test_env(self.repo, self.root / "isolated")
        self.assertNotIn("GROQ_API_KEY", env)
        self.assertNotIn("TAVILY_API_KEY", env)
        self.assertEqual(env["INTEL_DB"], str(self.root / "isolated" / "intel.db"))


if __name__ == "__main__":
    unittest.main()

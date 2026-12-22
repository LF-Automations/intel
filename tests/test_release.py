"""Regression checks for the public source distribution."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from intel.cli import main
from intel.session import abrir_banco


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(list(args)), 0, args)
        return out.getvalue()

    def test_default_directory_permissions(self):
        folder = self.root / "intel"
        folder.mkdir()
        for command in [("db", "init"), ("db", "info"), ("inv", "list")]:
            with self.subTest(command=command):
                folder.chmod(0o755)
                self.cli(*command)
                self.assertEqual(folder.stat().st_mode & 0o777, 0o700)

    def test_custom_parent_keeps_its_mode(self):
        self.root.chmod(0o750)
        os.environ["INTEL_DB"] = str(self.root / "custom.db")
        self.cli("db", "init")
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o750)

    def test_failed_migration_closes_connection(self):
        with mock.patch("intel.session.connect") as connect, \
                mock.patch("intel.session.migrate", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                abrir_banco()
            connect.return_value.close.assert_called_once_with()

    def test_offline_evidence_flow(self):
        sample = Path(__file__).resolve().parents[1] / "examples" / "invoice-note.txt"
        with mock.patch("socket.getaddrinfo", side_effect=AssertionError("DNS")), \
                mock.patch("socket.socket.connect", side_effect=AssertionError("network")):
            self.cli("db", "init")
            self.cli("inv", "add", "Invoice reconciliation")
            self.cli("document", "add", "1", "--title", "Synthetic workflow note",
                     "--url", "https://billing.example/notes", "--text-file", str(sample))
            self.cli("analyze", "1")
            self.assertIn("[needs_review] problem_report",
                          self.cli("evidence", "list", "--investigation", "1"))
            self.assertIn("https://billing.example/notes", self.cli("evidence", "show", "1"))
        with contextlib.closing(abrir_banco()) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall()[0][0], "ok")
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM usage_event").fetchone()[0], 0)

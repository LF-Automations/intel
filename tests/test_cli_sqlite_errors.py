import contextlib
import io
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from intel.cli import main


class TestCliSqliteErrors(unittest.TestCase):
    def test_operational_error_e_mostrado_sem_traceback(self):
        parser = mock.Mock()
        parser.parse_args.return_value = SimpleNamespace(
            func=mock.Mock(side_effect=sqlite3.OperationalError("database is locked"))
        )
        output = io.StringIO()
        with mock.patch("intel.cli.build_parser", return_value=parser), \
             contextlib.redirect_stderr(output):
            code = main([])
        self.assertEqual(code, 1)
        self.assertIn("Banco SQLite ocupado", output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())


if __name__ == "__main__":
    unittest.main()

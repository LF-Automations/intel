import sqlite3
import tempfile
import unittest
from pathlib import Path

from intel.db import connect, transaction


class TestTransactionRollback(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.conn = connect(Path(self.temp.name) / "transaction.db")
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE sample (value TEXT NOT NULL)")

    def test_erro_no_corpo_faz_rollback(self):
        with self.assertRaisesRegex(ValueError, "original"):
            with transaction(self.conn):
                self.conn.execute("INSERT INTO sample(value) VALUES ('discard')")
                raise ValueError("original")
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 0)

    def test_falha_no_commit_tenta_rollback_e_preserva_excecao(self):
        def deny_commit(action, arg1, arg2, database, trigger):
            if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.conn.set_authorizer(deny_commit)
        with self.assertRaises(sqlite3.DatabaseError):
            with transaction(self.conn):
                self.conn.execute("INSERT INTO sample(value) VALUES ('discard')")
        self.conn.set_authorizer(None)
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

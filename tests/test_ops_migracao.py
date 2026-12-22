import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from scripts.backup_db import backup_database
from scripts.validar_migracao import MigrationError, validate


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrate(conn):
    if conn.execute("PRAGMA user_version").fetchone()[0] == 19:
        conn.execute("CREATE VIEW descoberta AS SELECT * FROM evidence")
        conn.execute("PRAGMA user_version=20")
    return 20


class TestOpsMigracao(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "original.db"
        self.conn = connect(self.source)
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA wal_autocheckpoint=0")
        self.conn.execute("CREATE TABLE evidence(id INTEGER PRIMARY KEY, text TEXT)")
        self.conn.execute("PRAGMA user_version=19")
        self.conn.execute("INSERT INTO evidence VALUES (1, 'original')")
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()

    def run_validation(self, fn=migrate, allowed=None, start=19, end=20):
        return validate(self.source, self.run_dir, start, end,
                        {"view:descoberta"} if allowed is None else allowed, connect, fn)

    def test_backup_inclui_wal_sem_escrita_na_origem(self):
        self.assertTrue(Path(str(self.source) + "-wal").exists())
        destination = self.root / "backup.db"
        self.assertEqual(backup_database(self.source, destination), 19)
        with closing(sqlite3.connect(destination)) as conn:
            self.assertEqual(conn.execute("SELECT text FROM evidence").fetchall(), [("original",)])
        self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    def test_backup_nao_sobrescreve(self):
        destination = self.root / "backup.db"
        destination.write_bytes(b"preservar")
        with self.assertRaises(FileExistsError):
            backup_database(self.source, destination)
        self.assertEqual(destination.read_bytes(), b"preservar")

    def test_origem_inexistente_nao_cria_banco(self):
        missing = self.root / "missing.db"
        with self.assertRaises(FileNotFoundError):
            backup_database(missing, self.root / "backup.db")
        self.assertFalse(missing.exists())

    def test_migracao_aditiva_preserva_origem(self):
        report = self.run_validation()
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["idempotent"])
        self.assertEqual(self.conn.execute("PRAGMA user_version").fetchone()[0], 19)
        self.assertIsNone(self.conn.execute("SELECT name FROM sqlite_master WHERE name='descoberta'").fetchone())
        self.assertEqual(self.conn.execute("SELECT text FROM evidence").fetchone()[0], "original")

    def test_mesma_contagem_mas_valor_diferente_reprovado(self):
        def altered(conn):
            conn.execute("UPDATE evidence SET text='modificado'")
            return migrate(conn)
        with self.assertRaisesRegex(MigrationError, "registros"):
            self.run_validation(altered)
        report = json.loads((self.run_dir / "resultado.json").read_text())
        self.assertEqual(report["changed_tables"], ["evidence"])
        self.assertEqual(report["status"], "failed")

    def test_objeto_nao_autorizado(self):
        with self.assertRaisesRegex(MigrationError, "contrato"):
            self.run_validation(allowed={"view:outra"})

    def test_alteracao_schema_antigo_reprovada(self):
        def altered(conn):
            conn.execute("ALTER TABLE evidence ADD COLUMN extra TEXT")
            return migrate(conn)
        with self.assertRaisesRegex(MigrationError, "objetos antigos"):
            self.run_validation(altered)

    def test_segunda_migracao_com_mutacao_reprovada(self):
        def altered(conn):
            if conn.execute("PRAGMA user_version").fetchone()[0] == 20:
                conn.execute("INSERT INTO evidence VALUES (2, 'duplicado')")
            return migrate(conn)
        with self.assertRaisesRegex(MigrationError, "segunda migração"):
            self.run_validation(altered)

    def test_versao_origem_inesperada(self):
        with self.assertRaisesRegex(MigrationError, "origem"):
            self.run_validation(start=18)
        self.assertFalse((self.run_dir / "after.db").exists())

    def test_view_invalida_reprovada(self):
        def invalid(conn):
            conn.execute("CREATE VIEW descoberta AS SELECT * FROM inexistente")
            conn.execute("PRAGMA user_version=20")
            return 20
        with self.assertRaises(sqlite3.Error):
            self.run_validation(invalid)


if __name__ == "__main__":
    unittest.main()

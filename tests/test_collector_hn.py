import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from intel import governance, search_store
from intel.collector.hn import collect_task
from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate
from intel.orchestrator.store import OrchestratorError, claim_next_task, create_run, execute_run, get_run, run_summary
from intel.planner.core import build_plan
from intel.governance import ProviderNotAuthorized


class TestHnCollector(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conn = connect(Path(temp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.investigation_id = criar(
            self.conn,
            "Coleta HN",
            since="2025-01-01",
            until="2026-12-31",
            date_mode="strict",
        )
        self.plan = build_plan(
            "problemas de cobrança para pequenos negócios",
            since="2025-01-01",
            until="2026-12-31",
            date_mode="strict",
            investigation_id=self.investigation_id,
            results_per_query=5,
            sources=("hn_algolia",),
        )
        self.run_id = create_run(self.conn, self.investigation_id, self.plan)
        self.task = claim_next_task(self.conn, self.run_id)
        self.epoch = int(datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc).timestamp())

    def fake_fetch(self, url, policy):
        self.last_url = url
        return {
            "nbHits": 3,
            "hits": [{
                "objectID": "987654",
                "_tags": ["comment"],
                "story_title": "Problemas de cobrança em pequenos negócios",
                "comment_text": "Pagamentos atrasados geram trabalho manual recorrente.",
                "created_at_i": self.epoch,
                "author": "example-user",
                "points": 4,
            }],
        }

    def test_coleta_persiste_busca_ocorrencia_documento_e_vinculo(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        result = collect_task(
            self.conn, dict(self.task), investigation_id=self.investigation_id,
            fetch=self.fake_fetch,
        )
        self.assertEqual(result["provider"], "hn_algolia")
        self.assertEqual(result["saved_hits"], 1)
        self.assertEqual(result["unique_documents"], 1)
        saved = search_store.get_run_for_task(self.conn, self.task["id"])
        self.assertIsNotNone(saved)
        self.assertEqual(saved["id"], result["search_run_id"])
        self.assertEqual(saved["investigation_id"], self.investigation_id)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_hit WHERE run_id=?", (saved["id"],)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_document").fetchone()[0], 1)
        self.assertEqual(governance.usage_summary(self.conn, "hn_algolia")[0]["used"], 1)
        self.assertEqual(self.conn.execute(
            "SELECT attempts FROM orchestration_task WHERE id=?", (self.task["id"],)
        ).fetchone()[0], 1)
        params = parse_qs(urlsplit(self.last_url).query)
        self.assertEqual(params["query"][0], self.task["query"])
        self.assertIn("numericFilters", params)

    def test_sem_autorizacao_nao_faz_requisicao_nem_consume_cota(self):
        def forbidden_fetch(url, policy):
            raise AssertionError("A rede não deveria ser chamada")
        with self.assertRaises(ProviderNotAuthorized):
            collect_task(
                self.conn, dict(self.task), investigation_id=self.investigation_id,
                fetch=forbidden_fetch,
            )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_run").fetchone()[0], 0)
        self.assertEqual(governance.usage_summary(self.conn, "hn_algolia")[0]["used"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT attempts FROM orchestration_task WHERE id=?", (self.task["id"],)
        ).fetchone()[0], 0)

    def test_resultado_persistido_e_reutilizado_sem_segunda_busca(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        calls = []
        def fetch(url, policy):
            calls.append(url)
            return self.fake_fetch(url, policy)
        first = collect_task(
            self.conn, dict(self.task), investigation_id=self.investigation_id,
            fetch=fetch,
        )
        second = collect_task(
            self.conn, dict(self.task), investigation_id=self.investigation_id,
            fetch=fetch,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["search_run_id"], second["search_run_id"])
        self.assertFalse(first["reused_persisted_result"])
        self.assertTrue(second["reused_persisted_result"])
        self.assertEqual(governance.usage_summary(self.conn, "hn_algolia")[0]["used"], 1)
        self.assertEqual(self.conn.execute(
            "SELECT attempts FROM orchestration_task WHERE id=?", (self.task["id"],)
        ).fetchone()[0], 1)

    def test_filtro_strict_descarta_hit_antigo_antes_de_salvar(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        def old_fetch(url, policy):
            return {"nbHits": 1, "hits": [{
                "objectID": "old-1", "_tags": ["comment"],
                "comment_text": "Relato histórico", "story_title": "Histórico",
                "created_at_i": int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp()),
            }]}
        result = collect_task(
            self.conn, dict(self.task), investigation_id=self.investigation_id,
            fetch=old_fetch,
        )
        self.assertEqual(result["total_hits"], 1)
        self.assertEqual(result["saved_hits"], 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_document").fetchone()[0], 0)

    def test_execucao_completa_integrada_com_orquestrador_e_deduplicacao(self):
        # O setUp reivindica a primeira tarefa para os testes unitários do coletor;
        # devolve-a ao estado inicial para testar a execução real do orquestrador.
        self.conn.execute("UPDATE orchestration_task SET status='pending', attempts=0 WHERE id=?", (self.task["id"],))
        self.conn.execute("UPDATE orchestration_run SET status='pending', started_at=NULL WHERE id=?", (self.run_id,))
        governance.set_enabled(self.conn, "hn_algolia", True)
        calls = []
        def fetch(url, policy):
            calls.append(url)
            return self.fake_fetch(url, policy)
        handlers = {
            "hn_search": lambda task: collect_task(
                self.conn, task, investigation_id=self.investigation_id, fetch=fetch
            )
        }
        result = execute_run(self.conn, self.run_id, handlers)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["completed_now"], 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_run").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_hit").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_document").fetchone()[0], 1)
        self.assertEqual(search_store.count_unique_documents(self.conn, investigation_id=self.investigation_id), 1)
        self.assertEqual(governance.usage_summary(self.conn, "hn_algolia")[0]["used"], 2)
        self.assertEqual(run_summary(self.conn, self.run_id)["counts"]["completed"], 2)
        self.assertEqual(get_run(self.conn, self.run_id)["status"], "completed")
        attempts = [row["attempts"] for row in self.conn.execute(
            "SELECT attempts FROM orchestration_task WHERE run_id=? ORDER BY sequence", (self.run_id,)
        )]
        self.assertEqual(attempts, [1, 1])

    def test_falha_de_rede_consumiu_cota_e_orquestrador_marca_failed(self):
        self.conn.execute("UPDATE orchestration_task SET status='pending', attempts=0 WHERE id=?", (self.task["id"],))
        self.conn.execute("UPDATE orchestration_run SET status='pending', started_at=NULL WHERE id=?", (self.run_id,))
        governance.set_enabled(self.conn, "hn_algolia", True)
        def broken_fetch(url, policy):
            raise OSError("falha simulada de rede")
        handlers = {
            "hn_search": lambda task: collect_task(
                self.conn, task, investigation_id=self.investigation_id, fetch=broken_fetch
            )
        }
        with self.assertRaises(OrchestratorError):
            execute_run(self.conn, self.run_id, handlers)
        summary = run_summary(self.conn, self.run_id)
        self.assertEqual(summary["run"]["status"], "failed")
        self.assertEqual(summary["counts"]["failed"], 1)
        self.assertEqual(summary["counts"]["pending"], 1)
        self.assertEqual(governance.usage_summary(self.conn, "hn_algolia")[0]["used"], 1)
        self.assertEqual(self.conn.execute(
            "SELECT attempts FROM orchestration_task WHERE id=?", (self.task["id"],)
        ).fetchone()[0], 1)
        self.assertIn("OSError", self.conn.execute(
            "SELECT last_error FROM orchestration_task WHERE id=?", (self.task["id"],)
        ).fetchone()[0])

    def test_recusa_tarefa_que_nao_esta_running(self):
        pending = self.conn.execute(
            "SELECT * FROM orchestration_task WHERE id != ? ORDER BY sequence LIMIT 1",
            (self.task["id"],),
        ).fetchone()
        from intel.collector.hn import CollectorError
        with self.assertRaises(CollectorError):
            collect_task(self.conn, dict(pending), investigation_id=self.investigation_id, fetch=self.fake_fetch)


if __name__ == "__main__":
    unittest.main()

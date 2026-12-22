import tempfile
import unittest
from pathlib import Path

from intel import investigations, search_store
from intel.investigations import criar
from intel.orchestrator.store import create_run, claim_next_task
from intel.planner.core import build_plan
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.migrations import migrate


def hit(oid, **mudancas):
    base = dict(external_id=oid, kind="comment", url=f"https://news.ycombinator.com/item?id={oid}",
                target_url=None, title="T", text="texto", author="a",
                published_at="2026-03-02T10:00:00Z", score=None)
    base.update(mudancas)
    return SearchHit(**base)


def resultado(*hits, total=None):
    return SearchResult(provider="hn_algolia", query="invoicing",
                        params={"tags": "both", "limit": 20},
                        total=total if total is not None else len(hits), hits=tuple(hits))


class TestStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "teste.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)

    def test_salva_e_recupera(self):
        run_id = search_store.save_run(self.conn, resultado(hit("1"), hit("2"), total=99))
        run, hits = search_store.get_run(self.conn, run_id)
        self.assertEqual((run["query"], run["total_hits"], run["provider"]), ("invoicing", 99, "hn_algolia"))
        import json
        params = json.loads(run["params"])
        self.assertEqual({key: params[key] for key in ("limit", "tags")},
                         {"limit": 20, "tags": "both"})
        self.assertEqual(params["metrics"]["api_total_hits"], 99)
        self.assertEqual(params["metrics"]["unique_documents_in_page"], 2)
        self.assertEqual(params["metrics"]["new_documents"], 2)
        self.assertEqual([h["external_id"] for h in hits], ["1", "2"])

    def test_resultado_repetido_na_mesma_busca_e_ignorado(self):
        run_id = search_store.save_run(self.conn, resultado(hit("1"), hit("1")))
        _, hits = search_store.get_run(self.conn, run_id)
        self.assertEqual(len(hits), 1)

    def test_mesmo_resultado_em_buscas_diferentes_preserva_ocorrencias_sem_duplicar_documento(self):
        a = search_store.save_run(self.conn, resultado(hit("1")))
        b = search_store.save_run(self.conn, resultado(hit("1")))
        self.assertNotEqual(a, b)
        self.assertEqual(len(search_store.get_run(self.conn, a)[1]), 1)
        self.assertEqual(len(search_store.get_run(self.conn, b)[1]), 1)
        self.assertEqual(search_store.count_unique_documents(self.conn), 1)
        import json
        second_run, _ = search_store.get_run(self.conn, b)
        metrics = json.loads(second_run["params"])["metrics"]
        self.assertEqual(metrics["already_known_documents"], 1)
        self.assertEqual(metrics["new_documents"], 0)
        self.assertEqual(metrics["new_document_rate_pct"], 0.0)

    def test_associa_a_investigacao(self):
        inv = investigations.criar(self.conn, "Fiscal QA")
        run_id = search_store.save_run(self.conn, resultado(hit("1")), inv)
        run, _ = search_store.get_run(self.conn, run_id)
        self.assertEqual(run["investigation_id"], inv)

    def test_investigacao_inexistente_e_recusada_e_nada_fica_pela_metade(self):
        with self.assertRaises(Exception):
            search_store.save_run(self.conn, resultado(hit("1")), 999)
        self.assertEqual(search_store.list_runs(self.conn), [])

    def test_list_runs_mais_recente_primeiro(self):
        a = search_store.save_run(self.conn, resultado(hit("1")))
        b = search_store.save_run(self.conn, resultado(hit("1"), hit("2")))
        runs = search_store.list_runs(self.conn)
        self.assertEqual([r["id"] for r in runs], [b, a])
        self.assertEqual(runs[0]["saved"], 2)

    def test_vincula_busca_a_tarefa_running(self):
        inv_id = criar(self.conn, "Vinculo tarefa")
        plan = build_plan("cobrança para autônomos", investigation_id=inv_id, sources=("hn_algolia",))
        create_run(self.conn, inv_id, plan)
        task = claim_next_task(self.conn, 1)
        result = resultado(hit("task-1"))
        result = SearchResult(result.provider, task["query"], result.params, result.total, result.hits)
        run_id = search_store.save_run(
            self.conn, result, inv_id, orchestration_task_id=task["id"],
        )
        linked = search_store.get_run_for_task(self.conn, task["id"])
        self.assertEqual(linked["id"], run_id)

    def test_vinculo_de_tarefa_e_idempotente(self):
        inv_id = criar(self.conn, "Vinculo idempotente")
        plan = build_plan("cobrança para autônomos", investigation_id=inv_id, sources=("hn_algolia",))
        create_run(self.conn, inv_id, plan)
        task = claim_next_task(self.conn, 1)
        result = resultado(hit("task-2"))
        result = SearchResult(result.provider, task["query"], result.params, result.total, result.hits)
        revised = resultado(hit("task-2", title="Título revisado"))
        revised = SearchResult(revised.provider, task["query"], revised.params, revised.total, revised.hits)
        first = search_store.save_run(
            self.conn, result, inv_id, orchestration_task_id=task["id"],
        )
        second = search_store.save_run(
            self.conn, revised, inv_id, orchestration_task_id=task["id"],
        )
        self.assertEqual(first, second)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_run").fetchone()[0], 1)

    def test_nao_vincula_busca_a_tarefa_que_nao_esta_running(self):
        inv_id = criar(self.conn, "Tarefa pendente")
        plan = build_plan("cobrança para autônomos", investigation_id=inv_id, sources=("hn_algolia",))
        create_run(self.conn, inv_id, plan)
        task = self.conn.execute("SELECT id FROM orchestration_task ORDER BY id LIMIT 1").fetchone()
        with self.assertRaisesRegex(ValueError, "running"):
            search_store.save_run(
                self.conn, resultado(hit("task-3")), inv_id,
                orchestration_task_id=task["id"],
            )

    def test_persiste_diagnosticos_de_ruido_sem_descartar_resultados(self):
        hits = tuple(
            hit(
                f"bot-{index}",
                title="[New] Brex — Account Executive, Small Business (Tier 2)",
                text="Public job listing for a small business sales role.",
                author="github-actions[bot]",
            )
            for index in range(1, 10)
        )
        noisy = SearchResult(
            provider="github_issues", query="small business",
            params={"limit": 20}, total=9, hits=hits,
        )
        run_id = search_store.save_run(self.conn, noisy)
        run, saved_hits = search_store.get_run(self.conn, run_id)
        import json
        quality = json.loads(run["params"])["result_quality"]
        self.assertEqual(quality["status"], "review")
        self.assertEqual(quality["automated_author_count"], 9)
        self.assertEqual(quality["repeated_title_items"], 8)
        self.assertEqual(quality["discarded_hits"], 0)
        self.assertEqual(len(saved_hits), 9)

    def test_busca_inexistente(self):
        self.assertEqual(search_store.get_run(self.conn, 42), (None, []))

    def test_indice_fts5_encontra_documento_salvo(self):
        search_store.save_run(self.conn, resultado(hit("1", title="Gestão de cobrança", text="pagamentos atrasados")))
        encontrados = search_store.find_documents(self.conn, "cobrança")
        self.assertEqual([r["external_id"] for r in encontrados], ["1"])

    def test_indice_fts5_e_atualizado_quando_documento_e_atualizado(self):
        search_store.save_run(self.conn, resultado(hit("1", title="Cobrança antiga")))
        search_store.save_run(self.conn, resultado(hit("1", title="Gestão de pagamentos")))
        self.assertEqual(search_store.find_documents(self.conn, "pagamentos")[0]["external_id"], "1")
        self.assertEqual(search_store.find_documents(self.conn, "antiga"), [])
        doc = self.conn.execute(
            "SELECT title, text, content_hash FROM search_document WHERE external_id='1'"
        ).fetchone()
        import hashlib
        esperado = hashlib.sha256(f"{doc['title']}\0{doc['text']}".encode("utf-8")).hexdigest()
        self.assertEqual(doc["content_hash"], esperado)

    def test_consulta_fts5_vazia_e_limite_invalido_sao_recusados(self):
        for query, limit in (("", 20), ("pagamento", 0), ("pagamento", 101)):
            with self.assertRaises(ValueError):
                search_store.find_documents(self.conn, query, limit)


if __name__ == "__main__":
    unittest.main()

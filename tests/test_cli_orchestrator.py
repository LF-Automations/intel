import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.cli import main
from intel.db import connect
from intel import governance
from intel.investigations import criar
from intel.migrations import migrate
from intel.orchestrator.store import claim_next_task, complete_task


class TestCliOrchestrator(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / "intel.db"
        conn = connect(self.db_path)
        migrate(conn)
        self.inv_id = criar(
            conn, "Pesquisa CLI", "Problemas de cobrança para pequenos negócios",
            since="2025-01-01", until="2025-12-31", date_mode="strict",
        )
        conn.close()
        self.env = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db_path)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_create_persiste_plano_sem_requisicao_externa(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["orchestrator", "create", "--investigation", str(self.inv_id), "--sources", "hn_algolia"])
        self.assertEqual(code, 0)
        self.assertIn("Tarefas persistidas: 2", output.getvalue())
        self.assertIn("Nenhuma requisição externa", output.getvalue())
        conn = connect(self.db_path)
        try:
            run = conn.execute("SELECT * FROM orchestration_run").fetchone()
            self.assertEqual(run["status"], "pending")
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task").fetchone()[0], 2)
        finally:
            conn.close()

    def test_create_padrao_persiste_tarefas_das_tres_fontes(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["orchestrator", "create", "--investigation", str(self.inv_id)])
        self.assertEqual(code, 0)
        self.assertIn("hn_algolia, github_issues, stackexchange", output.getvalue())
        conn = connect(self.db_path)
        try:
            providers = {row[0] for row in conn.execute(
                "SELECT DISTINCT provider FROM orchestration_task"
            )}
            self.assertEqual(providers, {"hn_algolia", "github_issues", "stackexchange"})
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task").fetchone()[0], 6)
        finally:
            conn.close()

    def test_create_repetido_e_idempotente(self):
        output1, output2 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output1):
            self.assertEqual(main(["orch", "create", "--investigation", str(self.inv_id), "--sources", "hn_algolia"]), 0)
        with contextlib.redirect_stdout(output2):
            self.assertEqual(main(["orch", "create", "--investigation", str(self.inv_id), "--sources", "hn_algolia"]), 0)
        self.assertEqual(output1.getvalue().splitlines()[0], output2.getvalue().splitlines()[0])
        conn = connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_run").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task").fetchone()[0], 2)
        finally:
            conn.close()

    def test_status_e_tasks(self):
        with contextlib.redirect_stdout(io.StringIO()):
            main(["orchestrator", "create", "--investigation", str(self.inv_id), "--sources", "hn_algolia"])
        status = io.StringIO()
        with contextlib.redirect_stdout(status):
            self.assertEqual(main(["orchestrator", "status", "1"]), 0)
        self.assertIn("Estado: pending", status.getvalue())
        self.assertIn("pending: 2", status.getvalue())
        tasks = io.StringIO()
        with contextlib.redirect_stdout(tasks):
            self.assertEqual(main(["orchestrator", "tasks", "1"]), 0)
        self.assertIn("billing_finance", tasks.getvalue())

    def test_tasks_mostra_diagnosticos_heuristicos_da_busca(self):
        self._create_run()
        conn = connect(self.db_path)
        try:
            conn.execute(
                "UPDATE orchestration_task SET status='completed', result_json=? WHERE id=(SELECT id FROM orchestration_task ORDER BY sequence LIMIT 1)",
                ('{"search_run_id":33,"saved_hits":9,"total_hits":9,"unique_documents":9,'
                 '"metrics":{},"result_quality":{"status":"review","automated_author_count":9,'
                 '"repeated_title_items":8,"low_query_overlap_count":0,'
                 '"warnings":["automated_authors_present","repeated_titles_present"]}}',),
            )
        finally:
            conn.close()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["orchestrator", "tasks", "1"]), 0)
        self.assertIn("triagem heurística: review", output.getvalue())
        self.assertIn("bots=9", output.getvalue())
        self.assertIn("títulos repetidos=8", output.getvalue())

    def test_tasks_mostra_link_para_busca_persistida(self):
        self._create_run()
        conn = connect(self.db_path)
        try:
            task = claim_next_task(conn, 1)
            complete_task(conn, task["id"], {
                "search_run_id": 22, "total_hits": 5, "saved_hits": 3,
                "unique_documents": 3,
            })
        finally:
            conn.close()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["orchestrator", "tasks", "1"])
        self.assertEqual(code, 0)
        self.assertIn("busca #22", output.getvalue())
        self.assertIn("hits salvos: 3/5", output.getvalue())

    def test_execute_cli_integrado_ao_coletor_persiste_resultados(self):
        self._create_run()
        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "hn_algolia", True)
        finally:
            conn.close()
        response = {
            "nbHits": 2,
            "hits": [{
                "objectID": "cli-998", "_tags": ["comment"],
                "story_title": "Cobrança e pequenos negócios",
                "comment_text": "A cobrança manual toma tempo da equipe.",
                "created_at_i": 1740909600, "author": "test-user", "points": 2,
            }],
        }
        output = io.StringIO()
        def fake_get_json(url, policy, *, on_request_start=None):
            if on_request_start is not None:
                on_request_start()
            return response

        with mock.patch("builtins.input", return_value="EXECUTAR"), \
             mock.patch("intel.hn_search.safehttp.get_json", side_effect=fake_get_json), \
             contextlib.redirect_stdout(output):
            code = main(["orchestrator", "execute", "1", "--max-tasks", "1"])
        self.assertEqual(code, 0)
        self.assertIn("Tarefas concluídas nesta chamada: 1", output.getvalue())
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM search_run WHERE orchestration_task_id IS NOT NULL").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["investigation_id"], self.inv_id)
            self.assertEqual(conn.execute("SELECT count(*) FROM search_hit WHERE run_id=?", (row["id"],)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM search_document").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM usage_event WHERE provider='hn_algolia'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT status FROM orchestration_task WHERE id=(SELECT id FROM orchestration_task ORDER BY sequence LIMIT 1)").fetchone()[0], "completed")
        finally:
            conn.close()

    def test_resume_running_exige_confirmacao(self):
        with contextlib.redirect_stdout(io.StringIO()):
            main(["orchestrator", "create", "--investigation", str(self.inv_id), "--sources", "hn_algolia"])
        conn = connect(self.db_path)
        try:
            claim_next_task(conn, 1)
        finally:
            conn.close()
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            code = main(["orchestrator", "resume", "1"])
        self.assertEqual(code, 1)
        self.assertIn("--retry-running", error.getvalue())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["orchestrator", "resume", "1", "--retry-running"])
        self.assertEqual(code, 0)
        self.assertIn("Tarefas running reprogramadas: 1", output.getvalue())

    def test_investigacao_inexistente(self):
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            code = main(["orchestrator", "create", "--investigation", "999"])
        self.assertEqual(code, 1)
        self.assertIn("Investigação não encontrada", error.getvalue())


    def test_create_semantic_exige_autorizacao_groq(self):
        output, error = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = main([
                "orchestrator", "create", "--investigation", str(self.inv_id),
                "--sources", "hn_algolia", "--semantic",
            ])
        self.assertEqual(code, 1)
        self.assertIn("provider enable groq_llm", error.getvalue())
        self.assertEqual(output.getvalue(), "")
        conn = connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_run").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM usage_event WHERE provider='groq_llm'").fetchone()[0], 0)
        finally:
            conn.close()

    def test_create_semantic_cancelado_nao_chama_modelo(self):
        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "groq_llm", True)
        finally:
            conn.close()
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}), \
             mock.patch("builtins.input", return_value="NAO"), \
             mock.patch("intel.cli_orchestrator.enrich_plan") as enrich, \
             contextlib.redirect_stdout(output):
            code = main([
                "orchestrator", "create", "--investigation", str(self.inv_id),
                "--sources", "hn_algolia", "--semantic",
            ])
        self.assertEqual(code, 1)
        self.assertIn("Enriquecimento cancelado", output.getvalue())
        enrich.assert_not_called()
        conn = connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_run").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM usage_event WHERE provider='groq_llm'").fetchone()[0], 0)
        finally:
            conn.close()

    def test_create_semantic_rejeita_confirmacao_antiga(self):
        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "groq_llm", True)
        finally:
            conn.close()
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}), \
             mock.patch("builtins.input", return_value="ENRIQUECER"), \
             mock.patch("intel.cli_orchestrator.enrich_plan") as enrich, \
             contextlib.redirect_stdout(output):
            code = main([
                "orchestrator", "create", "--investigation", str(self.inv_id),
                "--sources", "hn_algolia", "--semantic",
            ])
        self.assertEqual(code, 1)
        self.assertIn("Enriquecimento cancelado", output.getvalue())
        enrich.assert_not_called()

    def test_create_semantic_pede_confirmacao_e_persiste_plano_enriquecido(self):
        import hashlib
        from intel.planner.core import _canonical_json

        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "groq_llm", True)
        finally:
            conn.close()

        def fake_enrich(_conn, plan, **kwargs):
            plan["semantic_enrichment"] = {
                "provider": "groq_llm", "model": "openai/gpt-oss-20b",
                "candidate_segment_count": 2, "problem_hypothesis_count": 3,
                "query_count": 1, "query_tasks_added": 1,
            }
            plan["plan_hash"] = hashlib.sha256(
                _canonical_json({key: value for key, value in plan.items() if key != "plan_hash"}).encode("utf-8")
            ).hexdigest()
            return plan

        output = io.StringIO()
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}), \
             mock.patch("builtins.input", return_value="ENRIQUECER GRATUITO"), \
             mock.patch("intel.cli_orchestrator.enrich_plan", side_effect=fake_enrich) as enrich, \
             contextlib.redirect_stdout(output):
            code = main([
                "orchestrator", "create", "--investigation", str(self.inv_id),
                "--sources", "hn_algolia", "--semantic",
            ])
        self.assertEqual(code, 0)
        self.assertIn("Enriquecimento semântico: concluído", output.getvalue())
        self.assertIn("plano Free", output.getvalue())
        self.assertIn("não é um limite financeiro", output.getvalue())
        self.assertIn("tarefas novas: 1", output.getvalue())
        self.assertIn("nenhuma pesquisa nas fontes de mercado", output.getvalue())
        enrich.assert_called_once()
        conn = connect(self.db_path)
        try:
            run = conn.execute("SELECT plan_json FROM orchestration_run").fetchone()
            self.assertIsNotNone(run)
            saved = __import__("json").loads(run["plan_json"])
            self.assertEqual(saved["semantic_enrichment"]["provider"], "groq_llm")
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task").fetchone()[0], 2)
        finally:
            conn.close()

    def test_create_semantic_sem_chave_nao_pede_confirmacao(self):
        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "groq_llm", True)
        finally:
            conn.close()
        error = io.StringIO()
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}), \
             mock.patch("builtins.input") as prompt, \
             contextlib.redirect_stderr(error):
            code = main([
                "orchestrator", "create", "--investigation", str(self.inv_id),
                "--sources", "hn_algolia", "--semantic",
            ])
        self.assertEqual(code, 1)
        self.assertIn("GROQ_API_KEY", error.getvalue())
        prompt.assert_not_called()

    def _create_run(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["orchestrator", "create", "--investigation", str(self.inv_id), "--sources", "hn_algolia"]), 0)

    def test_execute_sem_autorizacao_aborta_antes_de_reivindicar_tarefas(self):
        self._create_run()
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            code = main(["orchestrator", "execute", "1"])
        self.assertEqual(code, 1)
        self.assertIn("hn_algolia", error.getvalue())
        conn = connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task WHERE status='pending'").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT count(*) FROM usage_event").fetchone()[0], 0)
        finally:
            conn.close()

    def test_execute_cancelado_nao_consume_cota(self):
        self._create_run()
        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "hn_algolia", True)
        finally:
            conn.close()
        output = io.StringIO()
        with mock.patch("builtins.input", return_value="NAO"), contextlib.redirect_stdout(output):
            code = main(["orchestrator", "execute", "1"])
        self.assertEqual(code, 1)
        self.assertIn("Execução cancelada", output.getvalue())
        self.assertIn("Etapa selecionada: broad", output.getvalue())
        self.assertIn("consultas que serão enviadas (1)", output.getvalue())
        conn = connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM usage_event").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task WHERE status='pending'").fetchone()[0], 2)
        finally:
            conn.close()

    def test_execute_respeita_capacidade_restante_da_cota(self):
        self._create_run()
        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "hn_algolia", True)
            conn.execute(
                "INSERT INTO usage_event(provider, unit, amount, occurred_at, investigation_id, note) "
                "VALUES ('hn_algolia', 'request', 600, strftime('%Y-%m-%dT%H:%M:%SZ','now'), ?, 'teste de cota')",
                (self.inv_id,),
            )
        finally:
            conn.close()
        fake_result = {
            "search_run_id": 78, "provider": "hn_algolia", "query": "query",
            "total_hits": 0, "saved_hits": 0, "unique_documents": 0,
            "reused_persisted_result": False,
        }
        output = io.StringIO()
        error = io.StringIO()
        with mock.patch("builtins.input", return_value="EXECUTAR"), \
             mock.patch("intel.cli_orchestrator.collect_task", return_value=fake_result), \
             contextlib.redirect_stdout(output), \
             contextlib.redirect_stderr(error):
            code = main(["orchestrator", "execute", "1"])
        self.assertEqual(code, 1)
        self.assertIn("Aviso: algumas tarefas permanecerão pendentes", output.getvalue())
        self.assertIn("Nenhuma tarefa desta etapa pode ser executada", error.getvalue())
        conn = connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task WHERE status='completed'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task WHERE status='pending'").fetchone()[0], 2)
        finally:
            conn.close()

    def test_execute_mostra_consulta_e_processa_lote_apos_confirmacao(self):
        self._create_run()
        conn = connect(self.db_path)
        try:
            governance.set_enabled(conn, "hn_algolia", True)
        finally:
            conn.close()
        output = io.StringIO()
        fake_result = {
            "search_run_id": 77, "provider": "hn_algolia", "query": "query",
            "total_hits": 2, "saved_hits": 1, "unique_documents": 1,
            "reused_persisted_result": False,
        }
        def fake_collect(_conn, task, **_kwargs):
            task["_mark_external_attempt"]()
            return fake_result

        with mock.patch("builtins.input", return_value="EXECUTAR"), \
             mock.patch("intel.cli_orchestrator.collect_task", side_effect=fake_collect), \
             contextlib.redirect_stdout(output):
            code = main(["orchestrator", "execute", "1", "--max-tasks", "1"])
        self.assertEqual(code, 0)
        self.assertIn("Consulta exata:", output.getvalue())
        self.assertIn("Tarefas concluídas nesta chamada: 1", output.getvalue())
        self.assertIn("Tarefas ainda pendentes: 1", output.getvalue())
        conn = connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT status FROM orchestration_run WHERE id=1").fetchone()[0], "paused")
            self.assertEqual(conn.execute("SELECT status FROM orchestration_task WHERE sequence=1").fetchone()[0], "completed")
            self.assertEqual(conn.execute("SELECT count(*) FROM orchestration_task WHERE status='pending'").fetchone()[0], 1)
        finally:
            conn.close()

    def test_execute_encaminha_ids_exatos_filtrados_pela_cota(self):
        self._create_run()
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT id, payload_json FROM orchestration_task WHERE run_id=1 ORDER BY sequence"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            # Coloca as duas tarefas na mesma etapa para que ambas participem da seleção.
            for row in rows:
                payload = json.loads(row["payload_json"] or "{}")
                payload["stage"] = "broad"
                conn.execute(
                    "UPDATE orchestration_task SET payload_json=? WHERE id=?",
                    (json.dumps(payload, ensure_ascii=False), row["id"]),
                )
            # A primeira tarefa ficará sem cota; a segunda será elegível.
            conn.execute("UPDATE orchestration_task SET provider='hn_algolia' WHERE id=?", (rows[0]["id"],))
            conn.execute("UPDATE orchestration_task SET provider='github_issues' WHERE id=?", (rows[1]["id"],))
        finally:
            conn.close()

        def fake_usage_summary(_conn, provider):
            used = 600 if provider == "hn_algolia" else 0
            return [{"maximum": 600, "used": used, "unit": "request", "window": "day"}]

        output = io.StringIO()
        fake_result = {"completed_now": 1, "pending": 2, "status": "paused"}
        with mock.patch("builtins.input", return_value="EXECUTAR"), \
             mock.patch("intel.cli_orchestrator.governance.is_enabled", return_value=True), \
             mock.patch("intel.cli_orchestrator.governance.cooldown_remaining", return_value=0), \
             mock.patch("intel.cli_orchestrator.governance.usage_summary", side_effect=fake_usage_summary), \
             mock.patch("intel.cli_orchestrator.build_handlers", return_value={"hn_search": lambda _task: {}}), \
             mock.patch("intel.cli_orchestrator.execute_run", return_value=fake_result) as execute, \
             contextlib.redirect_stdout(output):
            code = main(["orchestrator", "execute", "1"])

        self.assertEqual(code, 0)
        execute.assert_called_once()
        kwargs = execute.call_args.kwargs
        self.assertEqual(kwargs.get("task_ids"), [rows[1]["id"]])
        self.assertNotIn("max_tasks", kwargs)
        self.assertIn(f"#{rows[1]['id']} |", output.getvalue())
        self.assertNotIn(f"#{rows[0]['id']} |", output.getvalue())



if __name__ == "__main__":
    unittest.main()

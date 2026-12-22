import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate
from intel.orchestrator.store import (
    OrchestratorError,
    claim_next_task,
    complete_task,
    create_run,
    execute_run,
    fail_task,
    get_run,
    list_tasks,
    pause_run,
    resume_run,
    run_summary,
    skip_task,
)
from intel.planner.core import build_plan


class OrchestratorFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conn = connect(Path(temp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.investigation_id = criar(
            self.conn,
            "Pesquisa de teste",
            "Problemas operacionais de pequenas empresas brasileiras",
            since="2025-01-01",
            until="2025-12-31",
            date_mode="strict",
        )
        self.plan = build_plan(
            "Problemas operacionais de pequenas empresas brasileiras",
            since="2025-01-01",
            until="2025-12-31",
            date_mode="strict",
            investigation_id=self.investigation_id,
            results_per_query=5,
            sources=("hn_algolia",),
        )
        self.run_id = create_run(self.conn, self.investigation_id, self.plan, now="2026-01-01T00:00:00Z")


class TestCreateRun(OrchestratorFixture):
    def test_persiste_plano_e_tarefas_em_ordem(self):
        run = get_run(self.conn, self.run_id)
        tasks = list_tasks(self.conn, self.run_id)
        self.assertEqual(run["status"], "pending")
        self.assertEqual(run["plan_hash"], self.plan["plan_hash"])
        self.assertEqual(len(tasks), 4)
        self.assertEqual([t["sequence"] for t in tasks], list(range(1, 5)))
        self.assertTrue(all(t["status"] == "pending" for t in tasks))
        self.assertEqual(tasks[0]["since_date"], "2025-01-01")
        self.assertEqual(tasks[0]["until_date"], "2025-12-31")

    def test_persiste_metadados_de_cluster_e_adequacao_da_fonte(self):
        plan = build_plan(
            "Problemas operacionais de pequenas empresas brasileiras",
            investigation_id=self.investigation_id,
            sources=("github_issues", "stackexchange"),
        )
        run_id = create_run(self.conn, self.investigation_id, plan)
        tasks = list_tasks(self.conn, run_id)
        self.assertEqual(len(tasks), 8)
        for task in tasks:
            payload = json.loads(task["payload_json"])
            self.assertIn(payload["problem_cluster_id"], {
                "billing_finance", "inventory_orders", "customer_channels", "manual_workflows",
            })
            self.assertEqual(payload["intent"], "problem_discovery")
            self.assertTrue(payload["source_fit"])
            self.assertTrue(payload["query_role"])
            self.assertIn(payload["dimension_id"], {
                "workflows_and_processes", "problems_and_impacts", "adoption_and_integration",
            })
        portuguese_task = next(
            json.loads(task["payload_json"]) for task in tasks
            if task["provider"] == "stackexchange"
        )
        self.assertEqual(portuguese_task["source_options"]["site"], "pt.stackoverflow")

    def test_mesmo_plano_e_idempotente(self):
        same = create_run(self.conn, self.investigation_id, self.plan)
        self.assertEqual(same, self.run_id)
        self.assertEqual(len(list_tasks(self.conn, same)), 4)

    def test_outro_plano_gera_outra_execucao(self):
        changed = build_plan(
            "Problemas de cobrança para freelancers", investigation_id=self.investigation_id,
            sources=("hn_algolia",),
        )
        another = create_run(self.conn, self.investigation_id, changed)
        self.assertNotEqual(another, self.run_id)

    def test_recusa_hash_alterado(self):
        invalid = dict(self.plan)
        invalid["brief"] = "Outro briefing"
        with self.assertRaisesRegex(OrchestratorError, "Hash do plano inválido"):
            create_run(self.conn, self.investigation_id, invalid)

    def test_recusa_contrato_de_pesquisa_invalido(self):
        invalid = json.loads(json.dumps(self.plan))
        invalid["market_research_plan"]["schema"] = "schema.invalido"
        from intel.planner.core import _canonical_json
        import hashlib
        invalid.pop("plan_hash")
        invalid["plan_hash"] = hashlib.sha256(_canonical_json(invalid).encode()).hexdigest()
        with self.assertRaisesRegex(OrchestratorError, "Contrato de pesquisa de mercado inválido"):
            create_run(self.conn, self.investigation_id, invalid)

    def test_persiste_consultas_genericas_com_dimensoes_no_payload(self):
        plan = build_plan(
            "Gestão de clínicas veterinárias",
            investigation_id=self.investigation_id,
            sources=("github_issues",),
        )
        run_id = create_run(self.conn, self.investigation_id, plan)
        tasks = list_tasks(self.conn, run_id)
        self.assertEqual(len(tasks), 6)
        dimensions = set()
        for task in tasks:
            payload = json.loads(task["payload_json"])
            self.assertIn(payload["dimension_id"], {
                "problems_and_impacts", "workflows_and_processes", "current_solutions",
                "competitors_and_substitutes", "adoption_and_integration", "counterevidence_and_risks",
            })
            dimensions.add(payload["dimension_id"])
        self.assertEqual(len(dimensions), 6)

    def test_recusa_plano_de_outra_investigacao(self):
        invalid = dict(self.plan)
        invalid["investigation_id"] = self.investigation_id + 100
        with self.assertRaises(OrchestratorError):
            create_run(self.conn, self.investigation_id, invalid)

    def test_recusa_consulta_maior_que_limite_do_provedor(self):
        invalid = json.loads(json.dumps(self.plan))
        invalid["queries"][0]["query"] = "x" * 201
        # Recalcula o hash para que a validação alcance o limite da consulta.
        from intel.planner.core import _canonical_json
        import hashlib
        invalid.pop("plan_hash")
        invalid["plan_hash"] = hashlib.sha256(_canonical_json(invalid).encode()).hexdigest()
        with self.assertRaisesRegex(OrchestratorError, "no máximo 200 caracteres"):
            create_run(self.conn, self.investigation_id, invalid)


class TestTaskLifecycle(OrchestratorFixture):
    def test_claim_e_completar_em_ordem(self):
        first = claim_next_task(self.conn, self.run_id, now="2026-01-02T00:00:00Z")
        self.assertEqual(first["sequence"], 1)
        self.assertEqual(first["status"], "running")
        complete_task(self.conn, first["id"], {"search_run_id": 12})
        row = self.conn.execute(
            "SELECT status, result_json FROM orchestration_task WHERE id=?", (first["id"],)
        ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertEqual(json.loads(row["result_json"])["search_run_id"], 12)
        second = claim_next_task(self.conn, self.run_id)
        self.assertEqual(second["sequence"], 2)

    def test_nao_permite_duas_tarefas_running(self):
        claim_next_task(self.conn, self.run_id)
        with self.assertRaisesRegex(OrchestratorError, "Já existe uma tarefa running"):
            claim_next_task(self.conn, self.run_id)

    def test_nao_conclui_tarefa_que_nao_esteja_running(self):
        first = list_tasks(self.conn, self.run_id)[0]
        with self.assertRaises(OrchestratorError):
            complete_task(self.conn, first["id"], {})

    def test_falha_interrompe_execucao_e_preserva_pendentes(self):
        task = claim_next_task(self.conn, self.run_id)
        fail_task(self.conn, task["id"], "HTTP 429\nlimite atingido")
        summary = run_summary(self.conn, self.run_id)
        self.assertEqual(summary["run"]["status"], "failed")
        self.assertEqual(summary["counts"]["failed"], 1)
        self.assertEqual(summary["counts"]["pending"], 3)
        saved_error = self.conn.execute(
            "SELECT last_error FROM orchestration_task WHERE id=?", (task["id"],)
        ).fetchone()[0]
        self.assertIn("HTTP 429 limite atingido", saved_error)

    def test_skip_mantem_rastreabilidade_do_motivo(self):
        first = list_tasks(self.conn, self.run_id)[0]
        skip_task(self.conn, first["id"], "Faceta fora do escopo")
        row = self.conn.execute("SELECT status, last_error FROM orchestration_task WHERE id=?", (first["id"],)).fetchone()
        self.assertEqual(row["status"], "skipped")
        self.assertEqual(row["last_error"], "Faceta fora do escopo")

    def test_pausa_nao_permite_tarefa_ativa(self):
        claim_next_task(self.conn, self.run_id)
        with self.assertRaisesRegex(OrchestratorError, "enquanto uma tarefa está running"):
            pause_run(self.conn, self.run_id)

    def test_pausa_e_retoma_sem_repetir_tarefas_concluidas(self):
        first = claim_next_task(self.conn, self.run_id)
        complete_task(self.conn, first["id"], {"ok": True})
        pause_run(self.conn, self.run_id)
        self.assertEqual(get_run(self.conn, self.run_id)["status"], "paused")
        result = resume_run(self.conn, self.run_id)
        self.assertEqual(result["pending"], 3)
        next_task = claim_next_task(self.conn, self.run_id)
        self.assertEqual(next_task["sequence"], 2)

    def test_running_exige_confirmacao_explicitamente(self):
        task = claim_next_task(self.conn, self.run_id)
        with self.assertRaisesRegex(OrchestratorError, "--retry-running"):
            resume_run(self.conn, self.run_id)
        result = resume_run(self.conn, self.run_id, retry_running=True)
        self.assertEqual(result["requeued_running"], 1)
        again = self.conn.execute("SELECT status, attempts, last_error FROM orchestration_task WHERE id=?", (task["id"],)).fetchone()
        self.assertEqual(again["status"], "pending")
        self.assertEqual(again["attempts"], 0)
        self.assertIn("pode ter ocorrido", again["last_error"])

    def test_failed_exige_confirmacao_e_limite_de_tentativas(self):
        task = claim_next_task(self.conn, self.run_id)
        fail_task(self.conn, task["id"], "erro")
        with self.assertRaisesRegex(OrchestratorError, "--retry-failed"):
            resume_run(self.conn, self.run_id)
        result = resume_run(self.conn, self.run_id, retry_failed=True)
        self.assertEqual(result["requeued_failed"], 1)
        self.assertEqual(self.conn.execute(
            "SELECT status FROM orchestration_task WHERE id=?", (task["id"],)
        ).fetchone()[0], "pending")

    def test_nao_retoma_execucao_concluida(self):
        for task in list_tasks(self.conn, self.run_id):
            claimed = claim_next_task(self.conn, self.run_id)
            complete_task(self.conn, claimed["id"], {})
        self.assertEqual(get_run(self.conn, self.run_id)["status"], "completed")
        with self.assertRaisesRegex(OrchestratorError, "já foi concluída"):
            resume_run(self.conn, self.run_id)


class TestGenericExecutor(OrchestratorFixture):
    def test_executor_sequencial_com_limite_pausa_e_continuidade(self):
        seen = []
        handler = lambda task: seen.append(task["sequence"]) or {"ok": True}
        result = execute_run(self.conn, self.run_id, {"hn_search": handler}, max_tasks=3)
        self.assertEqual(result, {"completed_now": 3, "pending": 1, "status": "paused"})
        self.assertEqual(seen, [1, 2, 3])
        resume_run(self.conn, self.run_id)
        result = execute_run(self.conn, self.run_id, {"hn_search": handler})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["pending"], 0)
        self.assertEqual(len(seen), 4)

    def test_falha_local_antes_da_requisicao_devolve_tarefa_pending_sem_tentativa(self):
        def handler(_task):
            raise ValueError("consulta inválida antes da rede")
        with self.assertRaisesRegex(OrchestratorError, "não consumiu tentativa"):
            execute_run(self.conn, self.run_id, {"hn_search": handler})
        summary = run_summary(self.conn, self.run_id)
        self.assertEqual(summary["run"]["status"], "paused")
        self.assertEqual(summary["counts"]["failed"], 0)
        self.assertEqual(summary["counts"]["pending"], 4)
        first = list_tasks(self.conn, self.run_id)[0]
        self.assertEqual(first["attempts"], 0)
        self.assertIn("consulta inválida", first["last_error"])

    def test_executor_para_no_primeiro_erro_depois_do_inicio_externo(self):
        def handler(task):
            task["_mark_external_attempt"]()
            raise RuntimeError("falha simulada após início da chamada")
        with self.assertRaisesRegex(OrchestratorError, "tentativa externa foi registrada"):
            execute_run(self.conn, self.run_id, {"hn_search": handler})
        summary = run_summary(self.conn, self.run_id)
        self.assertEqual(summary["counts"]["failed"], 1)
        self.assertEqual(summary["counts"]["pending"], 3)
        self.assertEqual(list_tasks(self.conn, self.run_id)[0]["attempts"], 1)

    def test_sqlite_error_antes_do_inicio_externo_devolve_pending(self):
        def handler(_task):
            raise sqlite3.OperationalError("database is locked")
        with self.assertRaisesRegex(OrchestratorError, "antes da comunicação externa"):
            execute_run(self.conn, self.run_id, {"hn_search": handler})
        first = list_tasks(self.conn, self.run_id)[0]
        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["attempts"], 0)

    def test_sqlite_error_apos_inicio_externo_preserva_running_para_revisao(self):
        def handler(task):
            task["_mark_external_attempt"]()
            raise sqlite3.OperationalError("database is locked")
        with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
            execute_run(self.conn, self.run_id, {"hn_search": handler})
        first = list_tasks(self.conn, self.run_id)[0]
        self.assertEqual(first["status"], "running")
        self.assertEqual(first["attempts"], 1)

    def test_callback_de_tentativa_incrementa_apenas_uma_vez(self):
        def handler(task):
            task["_mark_external_attempt"]()
            task["_mark_external_attempt"]()
            return {"ok": True}
        result = execute_run(self.conn, self.run_id, {"hn_search": handler}, max_tasks=1)
        self.assertEqual(result["completed_now"], 1)
        self.assertEqual(list_tasks(self.conn, self.run_id)[0]["attempts"], 1)


    def test_executor_sem_handler_nao_reivindica_tarefa(self):
        with self.assertRaisesRegex(OrchestratorError, "Não há executor registrado"):
            execute_run(self.conn, self.run_id, {})
        self.assertEqual(run_summary(self.conn, self.run_id)["counts"]["pending"], 4)

    def test_keyboard_interrupt_deixa_tarefa_running_para_revisao(self):
        def interrupt(_task):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            execute_run(self.conn, self.run_id, {"hn_search": interrupt})
        summary = run_summary(self.conn, self.run_id)
        self.assertEqual(summary["counts"]["running"], 1)
        with self.assertRaisesRegex(OrchestratorError, "--retry-running"):
            resume_run(self.conn, self.run_id)
        resume_run(self.conn, self.run_id, retry_running=True)
        self.assertEqual(run_summary(self.conn, self.run_id)["counts"]["pending"], 4)

    def test_resultado_nao_serializavel_falha_tarefa_apos_tentativa_externa(self):
        def handler(task):
            task["_mark_external_attempt"]()
            return {"bad": object()}
        with self.assertRaises(OrchestratorError):
            execute_run(self.conn, self.run_id, {"hn_search": handler})
        self.assertEqual(run_summary(self.conn, self.run_id)["counts"]["failed"], 1)
        self.assertEqual(list_tasks(self.conn, self.run_id)[0]["attempts"], 1)

    def test_executor_executa_somente_ids_selecionados_mesmo_nao_contiguos(self):
        tasks = list_tasks(self.conn, self.run_id)
        selected_ids = [tasks[0]["id"], tasks[2]["id"]]
        seen = []
        def handler(task):
            task["_mark_external_attempt"]()
            seen.append(task["sequence"])
            return {"ok": True}

        result = execute_run(self.conn, self.run_id, {"hn_search": handler}, task_ids=selected_ids)

        self.assertEqual(seen, [1, 3])
        self.assertEqual(result, {"completed_now": 2, "pending": 2, "status": "paused"})
        after = list_tasks(self.conn, self.run_id)
        self.assertEqual([task["status"] for task in after], ["completed", "pending", "completed", "pending"])
        self.assertEqual([task["attempts"] for task in after], [1, 0, 1, 0])

    def test_executor_rejeita_id_de_outra_execucao_sem_reivindicar_tarefas(self):
        other_plan = build_plan(
            "Gestão de clínicas veterinárias",
            investigation_id=self.investigation_id,
            sources=("hn_algolia",),
        )
        other_run_id = create_run(self.conn, self.investigation_id, other_plan)
        foreign_id = list_tasks(self.conn, other_run_id)[0]["id"]

        with self.assertRaisesRegex(OrchestratorError, "não pertence"):
            execute_run(self.conn, self.run_id, {"hn_search": lambda _task: {}}, task_ids=[foreign_id])

        self.assertEqual([task["status"] for task in list_tasks(self.conn, self.run_id)], ["pending"] * 4)
        self.assertEqual([task["attempts"] for task in list_tasks(self.conn, self.run_id)], [0] * 4)

    def test_executor_rejeita_id_que_deixou_de_estar_pending(self):
        first = claim_next_task(self.conn, self.run_id)
        complete_task(self.conn, first["id"], {"ok": True})

        with self.assertRaisesRegex(OrchestratorError, "não está"):
            execute_run(self.conn, self.run_id, {"hn_search": lambda _task: {}}, task_ids=[first["id"]])

        remaining = list_tasks(self.conn, self.run_id)
        self.assertEqual([task["status"] for task in remaining], ["completed", "pending", "pending", "pending"])
        self.assertEqual([task["attempts"] for task in remaining], [0, 0, 0, 0])

    def test_executor_valida_formato_da_lista_de_ids(self):
        first_id = list_tasks(self.conn, self.run_id)[0]["id"]
        invalid_selections = ([], [first_id, first_id], [True], [0], ["1"], "1")
        for selection in invalid_selections:
            with self.subTest(selection=selection):
                with self.assertRaises(OrchestratorError):
                    execute_run(
                        self.conn,
                        self.run_id,
                        {"hn_search": lambda _task: {}},
                        task_ids=selection,
                    )
        self.assertEqual([task["status"] for task in list_tasks(self.conn, self.run_id)], ["pending"] * 4)



class TestResultBounds(OrchestratorFixture):
    def test_resultado_json_acima_de_64k_e_recusado(self):
        task = claim_next_task(self.conn, self.run_id)
        with self.assertRaisesRegex(OrchestratorError, "64 KiB"):
            complete_task(self.conn, task["id"], {"data": "x" * 70000})
        self.assertEqual(
            self.conn.execute("SELECT status FROM orchestration_task WHERE id=?", (task["id"],)).fetchone()[0],
            "running",
        )


if __name__ == "__main__":
    unittest.main()

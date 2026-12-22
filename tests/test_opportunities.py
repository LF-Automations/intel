import tempfile
import unittest
from pathlib import Path

from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate
from intel.opportunities import store
from intel.problems import store as problem_store


class TestOpportunityStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = criar(self.conn, "Oportunidades")
        self.other_inv = criar(self.conn, "Outra investigação")
        self.cluster1 = self._cluster(self.inv, "Conciliação XRPL", "Recebedores de XRP podem precisar conciliar transações e faturas.")
        self.cluster2 = self._cluster(self.inv, "Entrada manual de faturas", "Empresas podem digitar manualmente dados de faturas.")
        self.other_cluster = self._cluster(self.other_inv, "Outro problema", "Hipótese de outro contexto.")

    def _cluster(self, investigation_id, label, statement):
        cluster_id, created = problem_store.create_cluster(
            self.conn, investigation_id=investigation_id, label=label,
            statement=statement, context_scope="business_workflow",
        )
        self.assertTrue(created)
        return cluster_id

    def _create(self, cluster_id=None, **kwargs):
        return store.create_opportunity(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id or self.cluster1,
            title=kwargs.pop("title", "Automação de conciliação XRPL"),
            statement=kwargs.pop("statement", "Hipótese: simplificar a conciliação de pagamentos XRPL e faturas."),
            **kwargs,
        )

    def _ready_fields(self):
        return {
            "buyer_hypothesis": "Pequenas empresas que recebem XRP e emitem faturas.",
            "current_alternatives_hypothesis": "Conferência manual em explorador XRPL e planilha.",
            "solution_hypothesis": "Ferramenta de associação de transações a faturas.",
            "value_proposition_hypothesis": "Reduzir tempo e erros de conciliação.",
            "key_assumptions": "O volume de transações justifica uma ferramenta dedicada.",
            "open_questions": "Quantas transações por mês e qual custo do processo atual?",
        }

    def test_create_gera_oportunidade_conclusao_e_vinculo_primary_atomicos(self):
        opportunity_id, created = self._create()
        self.assertTrue(created)
        item = store.get_opportunity(self.conn, self.inv, opportunity_id)
        self.assertEqual(item["status"], "draft")
        self.assertEqual(item["conclusion_status"], "draft")
        self.assertEqual(item["clusters"][0]["id"], self.cluster1)
        self.assertEqual(item["clusters"][0]["opportunity_relation"], "primary_problem")
        conclusion = self.conn.execute(
            "SELECT conclusion_type, status FROM conclusion WHERE id=?", (item["conclusion_id"],)
        ).fetchone()
        self.assertEqual(tuple(conclusion), ("opportunity", "draft"))
        relation = self.conn.execute(
            "SELECT relation FROM conclusion_claim WHERE conclusion_id=?", (item["conclusion_id"],)
        ).fetchone()[0]
        self.assertEqual(relation, "qualifies")
        event = item["history"][0]
        self.assertEqual(event["event_type"], "created")
        self.assertIn("primary_cluster", event["changed_fields"])
        self.assertEqual(event["snapshot"]["title"], "Automação de conciliação XRPL")

    def test_criacao_idempotente_para_mesmo_cluster_e_mesma_hipotese(self):
        first_id, created = self._create()
        second_id, created_again = self._create()
        self.assertEqual(first_id, second_id)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunity").fetchone()[0], 1)

    def test_cluster_nao_pode_ser_problema_primario_de_duas_oportunidades(self):
        self._create()
        with self.assertRaisesRegex(store.OpportunityError, "já é o problema primário"):
            self._create(title="Outra oportunidade")

    def test_adiciona_cluster_relacionado_e_vincula_claim_a_conclusao(self):
        opportunity_id, _ = self._create()
        self.assertTrue(store.add_related_cluster(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            cluster_id=self.cluster2, relation="related_problem",
            rationale="A digitação de dados pode ser uma etapa adjacente do mesmo fluxo.",
        ))
        item = store.get_opportunity(self.conn, self.inv, opportunity_id)
        self.assertEqual(len(item["clusters"]), 2)
        self.assertEqual(item["clusters"][1]["opportunity_relation"], "related_problem")
        relations = self.conn.execute(
            "SELECT relation FROM conclusion_claim WHERE conclusion_id=? ORDER BY claim_id",
            (item["conclusion_id"],),
        ).fetchall()
        self.assertEqual([row[0] for row in relations], ["qualifies", "qualifies"])
        self.assertEqual(item["history"][-1]["event_type"], "cluster_added")

    def test_recusa_cluster_de_outra_investigacao(self):
        with self.assertRaises(store.OpportunityError):
            self._create(cluster_id=self.other_cluster)

    def test_recusa_cluster_rejeitado(self):
        problem_store.review_cluster(
            self.conn, investigation_id=self.inv, cluster_id=self.cluster1,
            status="rejected", reason="Agrupamento incorreto.",
        )
        with self.assertRaisesRegex(store.OpportunityError, "cluster rejeitado"):
            self._create()

    def test_update_edita_hipoteses_conclusao_e_registra_snapshot(self):
        opportunity_id, _ = self._create()
        self.assertTrue(store.update_opportunity(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            changes={
                "buyer_hypothesis": "Operações financeiras de empresas que recebem XRP.",
                "statement": "Hipótese: reduzir o trabalho manual de conciliar pagamentos XRPL.",
            },
            reason="Refinamento após inspeção da fonte original.", actor="tester",
        ))
        item = store.get_opportunity(self.conn, self.inv, opportunity_id)
        self.assertEqual(item["buyer_hypothesis"], "Operações financeiras de empresas que recebem XRP.")
        self.assertTrue(item["statement"].startswith("Hipótese: reduzir"))
        event = item["history"][-1]
        self.assertEqual(event["event_type"], "updated")
        self.assertEqual(set(event["changed_fields"]), {"buyer_hypothesis", "statement"})
        self.assertEqual(event["snapshot"]["buyer_hypothesis"], item["buyer_hypothesis"])
        self.assertFalse(store.update_opportunity(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            changes={"buyer_hypothesis": item["buyer_hypothesis"]},
        ))

    def test_ready_for_validation_exige_hipoteses_essenciais(self):
        opportunity_id, _ = self._create()
        with self.assertRaisesRegex(store.OpportunityError, "Antes de marcar"):
            store.set_opportunity_status(
                self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
                status="ready_for_validation",
            )
        store.update_opportunity(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            changes=self._ready_fields(),
        )
        self.assertTrue(store.set_opportunity_status(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            status="ready_for_validation",
        ))
        item = store.get_opportunity(self.conn, self.inv, opportunity_id)
        self.assertEqual(item["status"], "ready_for_validation")
        self.assertEqual(item["history"][-1]["new_status"], "ready_for_validation")
        self.assertNotIn("validated", store.OPPORTUNITY_STATUSES)

    def test_nao_permite_remover_campo_obrigatorio_enquanto_ready(self):
        opportunity_id, _ = self._create()
        store.update_opportunity(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            changes=self._ready_fields(),
        )
        store.set_opportunity_status(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            status="ready_for_validation",
        )
        with self.assertRaisesRegex(store.OpportunityError, "pronto para validação"):
            store.update_opportunity(
                self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
                changes={"buyer_hypothesis": ""},
            )
        item = store.get_opportunity(self.conn, self.inv, opportunity_id)
        self.assertEqual(item["status"], "ready_for_validation")
        self.assertTrue(item["buyer_hypothesis"])

    def test_rejeicao_arquivamento_exigem_motivo(self):
        opportunity_id, _ = self._create()
        with self.assertRaisesRegex(store.OpportunityError, "Informe --reason"):
            store.set_opportunity_status(
                self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
                status="rejected",
            )
        self.assertTrue(store.set_opportunity_status(
            self.conn, investigation_id=self.inv, opportunity_id=opportunity_id,
            status="archived", reason="Investigação pausada.",
        ))
        self.assertEqual(store.list_opportunities(self.conn, self.inv), [])
        self.assertEqual(len(store.list_opportunities(self.conn, self.inv, include_closed=True)), 1)

    def test_lista_filtra_status_e_nao_vaza_outra_investigacao(self):
        opportunity_id, _ = self._create()
        self.assertEqual(len(store.list_opportunities(self.conn, self.inv)), 1)
        self.assertEqual(store.list_opportunities(self.conn, self.inv, status="needs_research"), [])
        self.assertIsNone(store.get_opportunity(self.conn, self.other_inv, opportunity_id))
        with self.assertRaises(store.OpportunityError):
            store.list_opportunities(self.conn, self.inv, status="validated")

    def test_update_sem_campos_e_rejeitado(self):
        opportunity_id, _ = self._create()
        with self.assertRaisesRegex(store.OpportunityError, "pelo menos um campo"):
            store.update_opportunity(
                self.conn, investigation_id=self.inv, opportunity_id=opportunity_id, changes={},
            )


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path

from intel import knowledge_store, search_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.investigations import criar
from intel.migrations import migrate
from intel.opportunities import experiments as store
from intel.opportunities import store as opportunity_store
from intel.problems import store as problem_store


class TestExperimentStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = criar(self.conn, "Experimentos")
        self.other_inv = criar(self.conn, "Outra investigação")
        cluster, _ = problem_store.create_cluster(
            self.conn, investigation_id=self.inv, label="Entrada manual de faturas",
            statement="Empresas podem digitar manualmente dados de faturas.",
            context_scope="business_workflow",
        )
        self.opportunity_id, _ = opportunity_store.create_opportunity(
            self.conn, investigation_id=self.inv, cluster_id=cluster,
            title="Automação da entrada de faturas",
            statement="Empresas podem gastar tempo inserindo dados de faturas manualmente.",
        )
        other_cluster, _ = problem_store.create_cluster(
            self.conn, investigation_id=self.other_inv, label="Outro problema",
            statement="Outro contexto de investigação.",
            context_scope="business_workflow",
        )
        self.other_opportunity_id, _ = opportunity_store.create_opportunity(
            self.conn, investigation_id=self.other_inv, cluster_id=other_cluster,
            title="Outra oportunidade", statement="Hipótese de outro contexto.",
        )

    def _create(self, **kwargs):
        values = {
            "investigation_id": self.inv,
            "opportunity_id": self.opportunity_id,
            "title": "Entrevistas sobre entrada de faturas",
            "hypothesis": "Pequenas empresas perdem tempo digitando dados de faturas.",
            "audience": "Pessoas responsáveis pelo financeiro de pequenas empresas.",
            "method": "Entrevistas semiestruturadas com demonstração do fluxo atual.",
            "success_criteria": "Pelo menos metade dos participantes relata recorrência e custo operacional.",
            "failure_criteria": "A maioria já automatiza o fluxo ou não considera o processo relevante.",
            "target_sample": 8,
        }
        values.update(kwargs)
        return store.create_experiment(self.conn, **values)

    def _running(self):
        experiment_id = self._create()
        store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="planned",
        )
        store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="running",
        )
        return experiment_id

    def _evidence(self, investigation_id=None, external_id="exp-doc"):
        investigation_id = investigation_id or self.inv
        hit = SearchHit(
            external_id=external_id, kind="story",
            url=f"https://example.com/{external_id}", target_url=None,
            title="Relato sobre faturas", text="A equipe digita os dados das faturas manualmente.",
            author="autor", published_at="2026-05-01T10:00:00Z", score=None,
        )
        result = SearchResult(
            provider="hn_algolia", query="invoice workflow", params={}, total=1, hits=(hit,),
        )
        search_store.save_run(self.conn, result, investigation_id)
        document_id = self.conn.execute(
            "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id=?",
            (external_id,),
        ).fetchone()["id"]
        evidence_id = knowledge_store.criar_evidencia(
            self.conn, investigation_id=investigation_id, document_id=document_id,
            excerpt="A equipe digita os dados das faturas manualmente.",
            evidence_type="problem_report", review_status="needs_review",
        )
        return evidence_id

    def test_cria_lista_e_mostra_experimento_com_snapshot(self):
        experiment_id = self._create()
        rows = store.list_experiments(self.conn, self.inv, self.opportunity_id)
        self.assertEqual([row["id"] for row in rows], [experiment_id])
        self.assertEqual(rows[0]["status"], "draft")
        item = store.get_experiment(self.conn, self.inv, experiment_id)
        self.assertEqual(item["opportunity_id"], self.opportunity_id)
        self.assertEqual(item["history"][0]["event_type"], "created")
        self.assertEqual(item["history"][0]["snapshot"]["experiment"]["hypothesis"], item["hypothesis"])

    def test_recusa_oportunidade_de_outra_investigacao(self):
        with self.assertRaisesRegex(store.ExperimentError, "não encontrada nesta investigação"):
            self._create(opportunity_id=self.other_opportunity_id)

    def test_recusa_oportunidade_rejeitada_ou_arquivada(self):
        opportunity_store.set_opportunity_status(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity_id,
            status="archived", reason="Hipótese encerrada.",
        )
        with self.assertRaisesRegex(store.ExperimentError, "rejeitada ou arquivada"):
            self._create()

    def test_validacao_de_campos_e_amostra(self):
        with self.assertRaises(store.ExperimentError):
            self._create(hypothesis=" ")
        with self.assertRaises(store.ExperimentError):
            self._create(target_sample=0)
        with self.assertRaises(store.ExperimentError):
            self._create(title="x" * 161)

    def test_atualiza_em_draft_e_planned_e_registra_historico(self):
        experiment_id = self._create()
        self.assertTrue(store.update_experiment(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            changes={"target_sample": 12, "method": "Entrevistas e observação do processo atual."},
            reason="Amostra refinada após planejar recrutamento.", actor="tester",
        ))
        store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="planned",
        )
        self.assertTrue(store.update_experiment(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            changes={"success_criteria": "Pelo menos 6 de 12 participantes descrevem o mesmo gargalo."},
        ))
        item = store.get_experiment(self.conn, self.inv, experiment_id)
        self.assertEqual(item["target_sample"], 12)
        self.assertEqual([event["event_type"] for event in item["history"]], [
            "created", "updated", "status_changed", "updated",
        ])

    def test_fluxo_de_status_exige_ordem_e_resultado_humano(self):
        experiment_id = self._create()
        with self.assertRaisesRegex(store.ExperimentError, "Transição de estado não permitida"):
            store.set_experiment_status(
                self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="running",
            )
        store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="planned",
        )
        store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="running",
        )
        with self.assertRaisesRegex(store.ExperimentError, "--result"):
            store.set_experiment_status(
                self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="completed",
            )
        self.assertTrue(store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="completed",
            result="mixed", result_summary="Parte dos participantes relata o gargalo; outra parte usa automação.",
            reason="Amostra concluída; evidências divergentes.",
        ))
        item = store.get_experiment(self.conn, self.inv, experiment_id)
        self.assertEqual(item["result"], "mixed")
        self.assertEqual(item["history"][-1]["new_status"], "completed")
        with self.assertRaisesRegex(store.ExperimentError, "Transição de estado não permitida"):
            store.set_experiment_status(
                self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="cancelled",
                reason="Tentar reabrir.",
            )

    def test_cancelamento_exige_motivo(self):
        experiment_id = self._create()
        with self.assertRaisesRegex(store.ExperimentError, "Informe --reason"):
            store.set_experiment_status(
                self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="cancelled",
            )
        self.assertTrue(store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="cancelled",
            reason="Acesso ao público-alvo indisponível.",
        ))

    def test_campos_ficam_congelados_depois_de_iniciar(self):
        experiment_id = self._running()
        with self.assertRaisesRegex(store.ExperimentError, "congelados"):
            store.update_experiment(
                self.conn, investigation_id=self.inv, experiment_id=experiment_id,
                changes={"hypothesis": "Outra hipótese substancialmente diferente."},
            )
        with self.assertRaisesRegex(Exception, "frozen"):
            self.conn.execute(
                "UPDATE opportunity_experiment SET hypothesis='alteração direta' WHERE id=?",
                (experiment_id,),
            )

    def test_observacoes_so_sao_admitidas_running_e_ficam_no_historico(self):
        experiment_id = self._create()
        with self.assertRaisesRegex(store.ExperimentError, "somente enquanto"):
            store.add_observation(
                self.conn, investigation_id=self.inv, experiment_id=experiment_id,
                observation_type="interview", summary="Participante descreveu o processo.",
            )
        store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="planned",
        )
        store.set_experiment_status(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id, status="running",
        )
        observation_id = store.add_observation(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            observation_type="interview", summary="Pessoa do financeiro descreveu digitação recorrente.",
            observed_at="2026-11-17", quantity=3,
            interpretation="Relato qualitativo; ainda não representa prevalência.",
        )
        rows = store.list_observations(self.conn, self.inv, experiment_id)
        self.assertEqual(rows[0]["id"], observation_id)
        self.assertEqual(rows[0]["observed_at"], "2026-11-17T00:00:00Z")
        self.assertEqual(rows[0]["quantity"], 3)
        item = store.get_experiment(self.conn, self.inv, experiment_id)
        self.assertEqual(item["history"][-1]["event_type"], "observation_added")
        self.assertEqual(item["history"][-1]["snapshot"]["observations"][0]["id"], observation_id)

    def test_tipos_quantidade_e_data_de_observacao_sao_validos(self):
        experiment_id = self._running()
        for kwargs in (
            {"observation_type": "customer_paid"},
            {"quantity": 0},
            {"observed_at": "2026-02-30"},
        ):
            payload = {
                "investigation_id": self.inv, "experiment_id": experiment_id,
                "observation_type": "interview", "summary": "Resumo anonimizado.",
            }
            payload.update(kwargs)
            with self.assertRaises(store.ExperimentError):
                store.add_observation(self.conn, **payload)

    def test_vincula_evidencia_existente_sem_alterar_revisao(self):
        experiment_id = self._running()
        observation_id = store.add_observation(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            observation_type="interview", summary="Participante descreveu o trabalho manual.",
        )
        evidence_id = self._evidence()
        self.assertTrue(store.add_observation_evidence(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            observation_id=observation_id, evidence_id=evidence_id, relation="supports",
            rationale="O documento é compatível com o relato observado.",
        ))
        self.assertFalse(store.add_observation_evidence(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            observation_id=observation_id, evidence_id=evidence_id, relation="supports",
            rationale="O documento é compatível com o relato observado.",
        ))
        linked = store.list_observations(self.conn, self.inv, experiment_id)[0]["evidence"][0]
        self.assertEqual(linked["review_status"], "needs_review")
        self.assertEqual(linked["relation"], "supports")
        self.assertEqual(
            self.conn.execute("SELECT review_status FROM evidence WHERE id=?", (evidence_id,)).fetchone()[0],
            "needs_review",
        )

    def test_evidencia_de_outra_investigacao_e_recusada(self):
        experiment_id = self._running()
        observation_id = store.add_observation(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            observation_type="interview", summary="Relato anonimizado.",
        )
        evidence_id = self._evidence(self.other_inv, "other-inv-doc")
        with self.assertRaisesRegex(store.ExperimentError, "não existe nesta investigação"):
            store.add_observation_evidence(
                self.conn, investigation_id=self.inv, experiment_id=experiment_id,
                observation_id=observation_id, evidence_id=evidence_id, relation="context",
            )

    def test_observacao_de_outro_experimento_nao_pode_ser_vinculada(self):
        first_id = self._running()
        second_id = self._running()
        observation_id = store.add_observation(
            self.conn, investigation_id=self.inv, experiment_id=second_id,
            observation_type="survey", summary="Respostas agregadas.", quantity=5,
        )
        evidence_id = self._evidence()
        with self.assertRaisesRegex(store.ExperimentError, "não pertence a este experimento"):
            store.add_observation_evidence(
                self.conn, investigation_id=self.inv, experiment_id=first_id,
                observation_id=observation_id, evidence_id=evidence_id, relation="context",
            )

    def test_eventos_e_observacoes_sao_separados_de_validacao_da_oportunidade(self):
        experiment_id = self._running()
        store.add_observation(
            self.conn, investigation_id=self.inv, experiment_id=experiment_id,
            observation_type="payment", summary="Um piloto pagou pelo serviço.",
        )
        opportunity = opportunity_store.get_opportunity(self.conn, self.inv, self.opportunity_id)
        self.assertEqual(opportunity["status"], "draft")
        self.assertNotIn("validated", opportunity_store.OPPORTUNITY_STATUSES)


if __name__ == "__main__":
    unittest.main()

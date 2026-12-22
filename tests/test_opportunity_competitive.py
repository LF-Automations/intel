import tempfile
import unittest
from pathlib import Path

from intel import investigations, knowledge_store, search_store
from intel.competitors import store as competitor_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.migrations import MIGRATIONS, migrate
from intel.opportunities import competitive as store
from intel.opportunities import store as opportunity_store
from intel.problems import store as problem_store


def _evidence(conn, investigation_id, external_id, text, status="needs_review"):
    hit = SearchHit(
        external_id=external_id, kind="story", url=f"https://{external_id}.example/source",
        target_url=None, title=f"Fonte {external_id}", text=text, author=f"autor-{external_id}",
        published_at="2026-11-01T12:00:00Z", score=1,
    )
    search_store.save_run(conn, SearchResult(
        provider="hn_algolia", query="competitive phase test", params={}, total=1, hits=(hit,)
    ), investigation_id)
    doc = conn.execute(
        "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id=?",
        (external_id,),
    ).fetchone()["id"]
    return knowledge_store.criar_evidencia(
        conn, investigation_id=investigation_id, document_id=doc, excerpt=text,
        evidence_type="institutional_information", review_status=status,
        context_scope="business_workflow",
    )


class TestOpportunityCompetitive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conn = connect(Path(temp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.inv = investigations.criar(self.conn, "Avaliação competitiva")
        self.other_inv = investigations.criar(self.conn, "Outra investigação")
        self.cluster, _ = problem_store.create_cluster(
            self.conn, investigation_id=self.inv, label="Conciliação manual",
            statement="Empresas podem precisar conciliar pagamentos e faturas manualmente.",
            context_scope="business_workflow",
        )
        self.opportunity, _ = opportunity_store.create_opportunity(
            self.conn, investigation_id=self.inv, cluster_id=self.cluster,
            title="Automação de conciliação",
            statement="Hipótese: reduzir trabalho manual na conciliação de pagamentos.",
        )
        self.ev_need = _evidence(
            self.conn, self.inv, "need-1", "A equipe relata conciliação manual de pagamentos e faturas."
        )
        self.ev_competitor = _evidence(
            self.conn, self.inv, "competitor-1", "A Empresa Alfa oferece sistema de gestão financeira."
        )
        self.ev_limitation = _evidence(
            self.conn, self.inv, "limitation-1", "A documentação informa limite de 100 transações por mês."
        )
        self.ev_contradiction = _evidence(
            self.conn, self.inv, "contradiction-1", "A versão atual possui integração de conciliação automática."
        )
        self.competitor = competitor_store.add_competitor(
            self.conn, investigation_id=self.inv, name="Empresa Alfa", domain="alfa.example",
            classification="direct",
        )["competitor"]["id"]
        competitor_store.add_relation_evidence(
            self.conn, investigation_id=self.inv, competitor_id=self.competitor,
            evidence_id=self.ev_competitor, relation="supports",
        )
        self._accept(self.ev_competitor)
        competitor_store.review_competitor(
            self.conn, investigation_id=self.inv, competitor_id=self.competitor,
            status="confirmed",
        )
        competitor_store.add_fact(
            self.conn, investigation_id=self.inv, competitor_id=self.competitor,
            attribute="limitation", value="Limite documentado de 100 transações mensais.",
            evidence_ids=[self.ev_limitation],
        )
        self.fact_id = self.conn.execute("SELECT max(id) FROM competitor_fact").fetchone()[0]
        self._accept(self.ev_limitation)
        competitor_store.review_fact(
            self.conn, investigation_id=self.inv, fact_id=self.fact_id, status="verified",
        )
        self.other_ev = _evidence(
            self.conn, self.other_inv, "other-1", "Documento pertencente a outra investigação."
        )

    def _accept(self, evidence_id):
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence_id, "accepted", reason="Fonte original conferida", reviewer="tester",
            confirm_current_source=True,
        )

    def _support_problem(self):
        self._accept(self.ev_need)
        problem_store.add_cluster_evidence(
            self.conn, investigation_id=self.inv, cluster_id=self.cluster,
            evidence_id=self.ev_need, relation="supports", rationale="Relato do processo atual.",
        )

    def test_documented_limitation_exige_fato_limitation_verified_do_mesmo_concorrente(self):
        with self.assertRaisesRegex(store.CompetitiveError, "não é uma limitação"):
            store.create_competitor_gap(
                self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
                competitor_id=self.competitor, gap_type="documented_limitation",
                scope="Plano e volume de transações por mês",
                statement="A documentação do plano analisado limita o processamento a 100 transações/mês.",
                competitor_fact_id=999,
            )

    def test_documented_limitation_e_reaberta_quando_fato_deixa_verified(self):
        gap_id, created = store.create_competitor_gap(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=self.competitor, gap_type="documented_limitation",
            scope="Plano e volume de transações por mês",
            statement="A documentação do plano analisado limita o processamento a 100 transações/mês.",
            competitor_fact_id=self.fact_id, rationale="Limitação explícita na documentação consultada.",
        )
        self.assertTrue(created)
        store.review_competitor_gap(
            self.conn, investigation_id=self.inv, gap_id=gap_id, status="accepted",
            reason="Texto da documentação e período do plano conferidos.",
        )
        self.assertEqual(store.get_competitor_gap(self.conn, self.inv, gap_id)["review_status"], "accepted")
        # A mudança na fonte original deve reabrir a cadeia inteira automaticamente:
        # evidência -> fato do concorrente -> avaliação da lacuna.
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, self.ev_limitation, "needs_review",
            reason="A fonte precisa de nova conferência.", reviewer="tester",
        )
        item = store.get_competitor_gap(self.conn, self.inv, gap_id)
        self.assertEqual(item["review_status"], "needs_review")
        self.assertEqual(item["fact_status"], "needs_review")

    def test_atualizacao_da_fonte_reabre_fato_competitivo_e_lacuna(self):
        gap_id, _ = store.create_competitor_gap(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=self.competitor, gap_type="documented_limitation",
            scope="Plano e volume de transações por mês",
            statement="A documentação consultada informa limite de 100 transações mensais.",
            competitor_fact_id=self.fact_id,
            rationale="Limitação explícita no documento original.",
        )
        store.review_competitor_gap(
            self.conn, investigation_id=self.inv, gap_id=gap_id, status="accepted",
            reason="Fonte e plano conferidos.",
        )
        old_version_id = self.conn.execute(
            "SELECT current_version_id FROM search_document WHERE id=(SELECT document_id FROM evidence WHERE id=?)",
            (self.ev_limitation,),
        ).fetchone()[0]

        updated = SearchHit(
            external_id="limitation-1", kind="story",
            url="https://limitation-1.example/source", target_url=None,
            title="Fonte limitation-1",
            text="A documentação atual informa limite de 250 transações mensais.",
            author="autor-limitation-1", published_at="2026-11-01T12:00:00Z", score=1,
        )
        search_store.save_run(self.conn, SearchResult(
            provider="hn_algolia", query="competitive source refresh", params={},
            total=1, hits=(updated,),
        ), self.inv)

        evidence = knowledge_store.obter_evidencia(self.conn, self.ev_limitation)
        fact = self.conn.execute(
            "SELECT review_status FROM competitor_fact WHERE id=?", (self.fact_id,),
        ).fetchone()
        gap = store.get_competitor_gap(self.conn, self.inv, gap_id)
        new_version_id = self.conn.execute(
            "SELECT current_version_id FROM search_document WHERE id=(SELECT document_id FROM evidence WHERE id=?)",
            (self.ev_limitation,),
        ).fetchone()[0]
        self.assertNotEqual(old_version_id, new_version_id)
        self.assertEqual(evidence["origin_version_id"], old_version_id)
        self.assertEqual(evidence["review_status"], "needs_review")
        self.assertEqual(evidence["source_version_status"], "superseded")
        self.assertEqual(fact["review_status"], "needs_review")
        self.assertEqual(gap["fact_status"], "needs_review")
        self.assertEqual(gap["review_status"], "needs_review")

    def test_unmet_need_exige_suporte_accepted_em_cluster_da_oportunidade(self):
        gap_id, _ = store.create_competitor_gap(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=self.competitor, gap_type="unmet_need",
            scope="Pequenas empresas com até 100 pagamentos mensais",
            statement="Pode existir necessidade não atendida de conciliar pagamentos e faturas neste segmento.",
            rationale="Avaliação limitada ao fluxo e segmento explicitados.",
        )
        with self.assertRaisesRegex(store.CompetitiveError, "suporte accepted"):
            store.review_competitor_gap(
                self.conn, investigation_id=self.inv, gap_id=gap_id,
                status="accepted", reason="Revisão inicial.",
            )
        self._support_problem()
        store.review_competitor_gap(
            self.conn, investigation_id=self.inv, gap_id=gap_id,
            status="accepted", reason="Necessidade apoiada por fonte aceita; cobertura limitada ao escopo.",
        )
        self.assertEqual(store.get_competitor_gap(self.conn, self.inv, gap_id)["review_status"], "accepted")

    def test_contraevidencia_accepted_reabre_gap_aceito(self):
        self._support_problem()
        gap_id, _ = store.create_competitor_gap(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=self.competitor, gap_type="unmet_need",
            scope="Pequenas empresas que emitem faturas",
            statement="Possível necessidade não atendida de conciliação manual neste contexto.",
        )
        store.review_competitor_gap(
            self.conn, investigation_id=self.inv, gap_id=gap_id,
            status="accepted", reason="Hipótese delimitada revisada.",
        )
        self._accept(self.ev_contradiction)
        store.add_gap_evidence(
            self.conn, investigation_id=self.inv, gap_id=gap_id,
            evidence_id=self.ev_contradiction, relation="contradicts",
            rationale="A fonte informa integração que pode resolver a necessidade.",
        )
        item = store.get_competitor_gap(self.conn, self.inv, gap_id)
        self.assertEqual(item["review_status"], "needs_review")
        self.assertEqual(item["evidence"][0]["relation"], "contradicts")

    def test_coverage_unknown_nao_pode_ser_aceito_como_lacuna(self):
        gap_id, _ = store.create_competitor_gap(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=self.competitor, gap_type="coverage_unknown",
            scope="Integração de conciliação XRPL no plano de entrada",
            statement="A cobertura documental disponível não permite concluir se o concorrente oferece esta integração.",
        )
        with self.assertRaisesRegex(store.CompetitiveError, "não pode ser aceito"):
            store.review_competitor_gap(
                self.conn, investigation_id=self.inv, gap_id=gap_id,
                status="accepted", reason="Não há dados.",
            )
        store.review_competitor_gap(
            self.conn, investigation_id=self.inv, gap_id=gap_id,
            status="reviewed_unknown", reason="Documentação consultada não esclarece este escopo.",
        )
        self.assertEqual(store.get_competitor_gap(self.conn, self.inv, gap_id)["review_status"], "reviewed_unknown")

        # A confirmação do concorrente também depende da fonte que o identifica.
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, self.ev_competitor, "needs_review",
            reason="A fonte original deixou de sustentar a identificação.", reviewer="tester",
        )
        relation = self.conn.execute(
            "SELECT review_status FROM investigation_competitor WHERE investigation_id=? AND competitor_id=?",
            (self.inv, self.competitor),
        ).fetchone()
        self.assertEqual(relation["review_status"], "needs_review")
        self.assertEqual(store.get_competitor_gap(self.conn, self.inv, gap_id)["review_status"], "needs_review")

    def test_remover_ultima_fonte_de_fato_reabre_lacuna(self):
        gap_id, _ = store.create_competitor_gap(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=self.competitor, gap_type="documented_limitation",
            scope="Plano e volume de transações por mês",
            statement="O plano documentado limita o processamento a 100 transações/mês.",
            competitor_fact_id=self.fact_id, rationale="Limitação explícita na documentação consultada.",
        )
        store.review_competitor_gap(
            self.conn, investigation_id=self.inv, gap_id=gap_id, status="accepted",
            reason="A fonte original e o escopo foram conferidos.",
        )
        self.conn.execute(
            "DELETE FROM competitor_fact_evidence WHERE fact_id=? AND evidence_id=?",
            (self.fact_id, self.ev_limitation),
        )
        fact = self.conn.execute(
            "SELECT review_status FROM competitor_fact WHERE id=?", (self.fact_id,),
        ).fetchone()
        self.assertEqual(fact["review_status"], "needs_review")
        self.assertEqual(store.get_competitor_gap(self.conn, self.inv, gap_id)["review_status"], "needs_review")

    def test_evidencia_de_outra_investigacao_e_recusada(self):
        gap_id, _ = store.create_competitor_gap(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=self.competitor, gap_type="coverage_unknown",
            scope="Integração X", statement="Cobertura não esclarecida no material coletado.",
        )
        with self.assertRaises(store.CompetitiveError):
            store.add_gap_evidence(
                self.conn, investigation_id=self.inv, gap_id=gap_id,
                evidence_id=self.other_ev, relation="context",
            )

    def test_fact_de_outro_competidor_e_recusado(self):
        other_comp = competitor_store.add_competitor(
            self.conn, investigation_id=self.inv, name="Empresa Beta", domain="beta.example",
        )["competitor"]["id"]
        with self.assertRaisesRegex(store.CompetitiveError, "não é uma limitação"):
            store.create_competitor_gap(
                self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
                competitor_id=other_comp, gap_type="documented_limitation",
                scope="Plano", statement="Limitação", competitor_fact_id=self.fact_id,
            )

    def test_adversarial_review_exige_cinco_campos_e_registra_historico(self):
        with self.assertRaisesRegex(store.CompetitiveError, "ao menos um campo"):
            store.set_adversarial_review(
                self.conn, investigation_id=self.inv, opportunity_id=self.opportunity, changes={},
            )
        fields = {
            "alternative_explanations": "O trabalho manual pode ser raro e resolvido com o ERP existente.",
            "counterevidence_sought": "Buscar ERPs e relatos de empresas que conciliam automaticamente.",
            "risks": "Baixo volume de pagamentos; dependência de APIs e mudanças de rede.",
            "dependencies": "Acesso confiável a dados de transação e integração contábil.",
            "abandonment_conditions": "Abandonar se entrevistas mostrarem volume baixo e solução atual suficiente.",
        }
        store.set_adversarial_review(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            changes={"alternative_explanations": fields["alternative_explanations"]},
        )
        with self.assertRaisesRegex(store.CompetitiveError, "preencha"):
            store.review_adversarial_review(
                self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
                status="reviewed", reason="Revisado.",
            )
        store.set_adversarial_review(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            changes={k: v for k, v in fields.items() if k != "alternative_explanations"},
        )
        store.review_adversarial_review(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            status="reviewed", reason="Alternativas, riscos, dependências e abandono examinados.",
            reviewer="tester",
        )
        item = store.get_adversarial_review(self.conn, self.inv, self.opportunity)
        self.assertEqual(item["review_status"], "reviewed")
        self.assertEqual(len(item["history"]), 3)
        store.set_adversarial_review(
            self.conn, investigation_id=self.inv, opportunity_id=self.opportunity,
            changes={"risks": "Risco revisado após uma nova fonte."},
        )
        item = store.get_adversarial_review(self.conn, self.inv, self.opportunity)
        self.assertEqual(item["review_status"], "needs_review")

    def test_revisao_nao_vaza_outra_investigacao(self):
        with self.assertRaises(store.CompetitiveError):
            store.list_competitor_gaps(self.conn, self.other_inv, self.opportunity)
        with self.assertRaises(store.CompetitiveError):
            store.get_adversarial_review(self.conn, self.other_inv, self.opportunity)


if __name__ == "__main__":
    unittest.main()

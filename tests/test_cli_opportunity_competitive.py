import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel import investigations, knowledge_store, search_store
from intel.cli import main
from intel.competitors import store as competitor_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.migrations import migrate
from intel.opportunities import store as opportunity_store
from intel.problems import store as problem_store


class TestCliOpportunityCompetitive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "intel.db"
        conn = connect(self.db_path)
        migrate(conn)
        self.inv = investigations.criar(conn, "CLI Fase 7.3")
        self.cluster, _ = problem_store.create_cluster(
            conn, investigation_id=self.inv, label="Conciliação manual",
            statement="Empresas podem precisar conciliar pagamentos e faturas manualmente.",
            context_scope="business_workflow",
        )
        self.opportunity, _ = opportunity_store.create_opportunity(
            conn, investigation_id=self.inv, cluster_id=self.cluster,
            title="Automação de conciliação",
            statement="Hipótese: reduzir trabalho manual na conciliação.",
        )
        hit = SearchHit(
            external_id="competitor-cli", kind="story", url="https://alpha.example/about",
            target_url=None, title="Alpha", text="A Empresa Alfa oferece gestão financeira.",
            author="public", published_at="2026-11-01T10:00:00Z", score=1,
        )
        search_store.save_run(conn, SearchResult(
            provider="hn_algolia", query="alpha", params={}, total=1, hits=(hit,)
        ), self.inv)
        doc = conn.execute(
            "SELECT id FROM search_document WHERE external_id='competitor-cli'"
        ).fetchone()["id"]
        evidence_id = knowledge_store.criar_evidencia(
            conn, investigation_id=self.inv, document_id=doc,
            excerpt="A Empresa Alfa oferece gestão financeira.",
            evidence_type="institutional_information", review_status="needs_review",
        )
        knowledge_store.atualizar_revisao_evidencia(
            conn, evidence_id, "accepted", reason="Fonte original conferida", reviewer="tester",
            confirm_current_source=True,
        )
        self.competitor = competitor_store.add_competitor(
            conn, investigation_id=self.inv, name="Empresa Alfa", domain="alpha.example",
        )["competitor"]["id"]
        competitor_store.add_relation_evidence(
            conn, investigation_id=self.inv, competitor_id=self.competitor,
            evidence_id=evidence_id, relation="supports",
        )
        competitor_store.review_competitor(
            conn, investigation_id=self.inv, competitor_id=self.competitor,
            status="confirmed",
        )
        conn.close()
        patcher = mock.patch.dict(os.environ, {"INTEL_DB": str(self.db_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        self.assertEqual(code, expected, msg=f"stdout={out.getvalue()} stderr={err.getvalue()}")
        return out.getvalue(), err.getvalue()

    def test_gap_cli_create_list_show_and_mark_unknown(self):
        add, _ = self.run_cli([
            "opportunities", "gap", "add", str(self.inv), str(self.opportunity),
            str(self.competitor), "--type", "coverage_unknown",
            "--scope", "Integração com conciliação XRPL no plano de entrada",
            "--statement", "A cobertura documental não permite concluir se a integração está disponível.",
        ])
        self.assertIn("Avaliação competitiva #1 criada", add)
        listing, _ = self.run_cli([
            "opportunities", "gap", "list", str(self.inv), str(self.opportunity),
        ])
        self.assertIn("coverage_unknown", listing)
        detail, _ = self.run_cli(["opportunities", "gap", "show", str(self.inv), "1"])
        self.assertIn("cobertura documental", detail)
        self.run_cli([
            "opportunities", "gap", "review", str(self.inv), "1",
            "--status", "reviewed_unknown",
            "--reason", "A documentação pública consultada não esclarece o escopo.",
        ])
        detail, _ = self.run_cli(["opportunities", "gap", "show", str(self.inv), "1"])
        self.assertIn("reviewed_unknown", detail)
        self.assertIn("cobertura desconhecida", detail)

    def test_adversarial_cli_requires_all_fields_and_review_reason(self):
        self.run_cli([
            "opportunities", "adversarial", "set", str(self.inv), str(self.opportunity),
            "--alternative-explanations", "O processo pode ser raro e já resolvido por ERP.",
            "--counterevidence-sought", "Buscar concorrentes com conciliação automática.",
            "--risks", "Baixo volume e dependência de APIs.",
            "--dependencies", "Acesso aos dados do sistema financeiro.",
            "--abandonment-conditions", "Abandonar se a dor for pouco frequente.",
        ])
        output, _ = self.run_cli([
            "opportunities", "adversarial", "review", str(self.inv), str(self.opportunity),
            "--status", "reviewed", "--reason", "Checklist adversarial concluído.",
        ])
        self.assertIn("nenhuma validação de mercado", output)
        detail, _ = self.run_cli([
            "opportunities", "adversarial", "show", str(self.inv), str(self.opportunity),
        ])
        self.assertIn("[reviewed]", detail)
        self.assertIn("Condições para abandonar", detail)

    def test_gap_accept_invalid_returns_error_instead_of_silent_promotion(self):
        self.run_cli([
            "opportunities", "gap", "add", str(self.inv), str(self.opportunity),
            str(self.competitor), "--type", "unmet_need",
            "--scope", "Empresas de pequeno porte",
            "--statement", "Necessidade não atendida de conciliar pagamentos.",
        ])
        _, err = self.run_cli([
            "opportunities", "gap", "review", str(self.inv), "1",
            "--status", "accepted", "--reason", "Revisado.",
        ], expected=1)
        self.assertIn("suporte accepted", err)


if __name__ == "__main__":
    unittest.main()

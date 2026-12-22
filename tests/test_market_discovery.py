import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel import governance, investigations, search_store
from intel.competitors import market_discovery, store as competitor_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.knowledge_store import criar_evidencia
from intel.migrations import migrate
from intel.opportunities import store as opportunity_store
from intel.problems import store as problem_store
from intel.search_store import save_run


class TestMarketDiscovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.conn = connect(Path(temp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = investigations.criar(self.conn, "Faturas Brasil")
        self.cluster, _ = problem_store.create_cluster(
            self.conn, investigation_id=self.inv, label="Entrada manual de faturas",
            statement="Empresas podem gastar tempo digitando manualmente dados de faturas.",
            context_scope="business_workflow",
        )
        self.opportunity, _ = opportunity_store.create_opportunity(
            self.conn, investigation_id=self.inv, cluster_id=self.cluster,
            title="Automação da entrada de dados de faturas",
            statement="Hipótese: automatizar a captura de dados de faturas.",
            fields={
                "buyer_hypothesis": "Pequenas empresas e escritórios financeiros.",
                "geography_hypothesis": "Brasil",
            },
        )
        governance.set_enabled(self.conn, "tavily", True)
        self.environ = {"TAVILY_API_KEY": "tvly-test"}

    def result(self, query, hits):
        return SearchResult(
            provider="tavily", query=query, params={"limit": 5}, total=len(hits),
            hits=tuple(hits), diagnostics={"raw_items_received": len(hits), "valid_items": len(hits)},
        )

    def hit(self, external_id, url, title, text, score=80):
        return SearchHit(
            external_id=external_id, kind="webpage", url=url, target_url=None,
            title=title, text=text, author="", published_at=None, score=score,
        )

    def test_query_builder_gera_buscas_pt_e_en_sem_rede(self):
        queries = market_discovery.build_discovery_queries(
            self.conn, self.inv, self.opportunity,
        )
        values = [item["query"].lower() for item in queries]
        self.assertGreaterEqual(len(queries), 4)
        self.assertTrue(any("faturas" in item for item in values))
        self.assertTrue(any("invoice processing" in item for item in values))
        self.assertTrue(any("pricing" in item for item in values))
        self.assertTrue(any("brasil" in item for item in values))

    def test_descoberta_cria_candidatos_e_evidencias_pendentes_sem_confirmar(self):
        queries = market_discovery.build_discovery_queries(
            self.conn, self.inv, self.opportunity, max_queries=2,
        )
        responses = [
            self.result(queries[0]["query"], [
                self.hit("a", "https://www.acme.example/product", "Acme Invoice Automation",
                         "Acme provides invoice automation software for small businesses.", 88),
                self.hit("b", "https://www.g2.com/products/acme", "Acme reviews",
                         "Acme invoice software reviews.", 70),
            ]),
            self.result(queries[1]["query"], [
                self.hit("c", "https://www.acme.example/pricing", "Acme Pricing",
                         "Acme invoice automation software pricing plans.", 75),
            ]),
        ]
        with mock.patch("intel.competitors.market_discovery.tavily_search.search", side_effect=responses):
            summary = market_discovery.execute_competitor_discovery(
                self.conn, self.inv, self.opportunity, max_queries=2, max_results=5,
                environ=self.environ,
            )
        self.assertEqual(summary["queries_completed"], 2)
        self.assertEqual(summary["results"], 3)
        self.assertEqual(len(summary["candidate_ids"]), 1)
        competitor_id = summary["candidate_ids"][0]
        candidate = competitor_store.get_competitor(self.conn, self.inv, competitor_id)
        self.assertEqual(candidate["relation"]["review_status"], "candidate")
        self.assertEqual(candidate["relation"]["primary_domain"], "acme.example")
        self.assertEqual(len(candidate["evidence"]), 2)
        self.assertEqual(len(candidate["pages"]), 2)
        self.assertTrue(all(page["identity_candidate"] == "Acme" for page in candidate["pages"]))
        self.assertTrue(all(page["review_status"] == "candidate" for page in candidate["pages"]))
        self.assertTrue(all(row["evidence_status"] == "needs_review" for row in candidate["evidence"]))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], 3)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_run").fetchone()[0], 2)

    def test_consultas_especializadas_para_xrpl_e_faturas(self):
        xrpl_cluster, _ = problem_store.create_cluster(
            self.conn, investigation_id=self.inv, label="XRPL",
            statement="Recebimentos XRP precisam ser conciliados com faturas.",
            context_scope="business_workflow",
        )
        xrpl_opportunity, _ = opportunity_store.create_opportunity(
            self.conn, investigation_id=self.inv, cluster_id=xrpl_cluster,
            title="Conciliação de pagamentos XRPL",
            statement="Negócios podem associar transações XRP às faturas.",
            fields={"geography_hypothesis": "Brasil"},
        )
        xrpl_queries = market_discovery.build_discovery_queries(
            self.conn, self.inv, xrpl_opportunity,
        )
        xrpl_text = " ".join(item["query"].lower() for item in xrpl_queries)
        self.assertIn("xrpl", xrpl_text)
        self.assertIn("xrp", xrpl_text)
        self.assertIn("invoice", xrpl_text)
        invoice_queries = market_discovery.build_discovery_queries(
            self.conn, self.inv, self.opportunity,
        )
        invoice_text = " ".join(item["query"].lower() for item in invoice_queries)
        self.assertIn("ocr", invoice_text)
        self.assertIn("accounts payable", invoice_text)
        self.assertIn("captura de dados de faturas", invoice_text)

    def test_filtro_rejeita_artigo_diretorio_e_automacao_sem_relacao(self):
        opportunity = opportunity_store.get_opportunity(self.conn, self.inv, self.opportunity)
        profile = market_discovery._opportunity_search_profile(opportunity)
        rejected = [
            self.hit("list", "https://vendor.example/blog/best-invoice-tools", "Best Invoice Processing Tools", "Invoice processing software comparison."),
            self.hit("directory", "https://www.b2bstack.com.br/products/acme", "Acme invoice software", "Invoice automation product."),
            self.hit("rpa", "https://automationanywhere.com/platform", "Agentic Automation Platform", "Business automation software for enterprise workflows."),
            self.hit("marketing", "https://insiderone.com/platform", "Insider One Marketing Platform", "Omnichannel marketing automation software."),
        ]
        for hit in rejected:
            self.assertIsNone(market_discovery._candidate_relevance(hit, profile), hit.url)

    def test_filtra_resultado_editorial_mas_aceita_produto_de_captura(self):
        opportunity = opportunity_store.get_opportunity(self.conn, self.inv, self.opportunity)
        profile = market_discovery._opportunity_search_profile(opportunity)
        vendor = self.hit(
            "vendor", "https://acme.example/product/invoice-capture",
            "Acme Invoice Capture", "OCR and automated invoice data extraction software for accounts payable.", 90,
        )
        relevance = market_discovery._candidate_relevance(vendor, profile)
        self.assertIsNotNone(relevance)
        self.assertIn("invoice", relevance["anchors"])
        self.assertIn("capture", relevance["anchors"])

    def _create_market_opportunity(self, title, statement):
        cluster_id, _ = problem_store.create_cluster(
            self.conn, investigation_id=self.inv, label=title,
            statement=statement, context_scope="business_workflow",
        )
        opportunity_id, _ = opportunity_store.create_opportunity(
            self.conn, investigation_id=self.inv, cluster_id=cluster_id,
            title=title, statement=f"Hipótese: {statement}",
            fields={"buyer_hypothesis": "Pequenas empresas", "geography_hypothesis": "Brasil"},
        )
        return opportunity_id

    def test_perfis_dinamicos_cobrem_clusters_do_planner_alem_de_faturas(self):
        cases = [
            (
                "Gestão de estoque e pedidos",
                "O saldo de estoque não sincroniza com pedidos e exige atualização manual.",
                "inventory_orders",
                self.hit("inventory", "https://stockflow.example/products/inventory", "Stock Management Platform",
                         "Inventory management software for real-time stock synchronization and warehouse operations."),
                "inventory management",
            ),
            (
                "Atendimento por WhatsApp e omnichannel",
                "Mensagens de clientes ficam espalhadas entre canais e tickets de suporte.",
                "customer_channels",
                self.hit("support", "https://helpdesk.example/product/whatsapp", "WhatsApp Customer Support Platform",
                         "Customer support and helpdesk software with WhatsApp Business integration and ticket management."),
                "whatsapp",
            ),
            (
                "Automação de planilhas e entrada manual de dados",
                "Equipes repetem digitação manual e sincronizam dados entre planilhas e sistemas.",
                "manual_workflows",
                self.hit("sheets", "https://sheetflow.example/platform/automation", "Spreadsheet Automation Software",
                         "Spreadsheet automation platform for manual data entry and business workflow integration."),
                "spreadsheet automation",
            ),
            (
                "Limpeza de recursos AWS abandonados",
                "Volumes EBS desconectados e Elastic IPs sem uso geram desperdício na nuvem.",
                "cloud_resource_hygiene",
                self.hit("cloud", "https://cloudclean.example/product/cloud-assets", "Cloud Resource Cleanup Platform",
                         "Cloud resource cleanup software detects unattached EBS volumes and unused Elastic IPs."),
                "orphaned cloud resources",
            ),
        ]
        for title, statement, expected_cluster, hit, query_anchor in cases:
            with self.subTest(cluster=expected_cluster):
                opportunity_id = self._create_market_opportunity(title, statement)
                opportunity = opportunity_store.get_opportunity(self.conn, self.inv, opportunity_id)
                profile = market_discovery._opportunity_search_profile(opportunity)
                self.assertEqual(profile["family"], "planner_catalog")
                self.assertIn(expected_cluster, profile["cluster_ids"])
                self.assertIsNotNone(market_discovery._candidate_relevance(hit, profile))
                queries = market_discovery.build_discovery_queries(self.conn, self.inv, opportunity_id)
                self.assertTrue(any(query_anchor in item["query"].casefold() for item in queries))

    def test_tema_nao_catalogado_permanece_no_fallback_generico(self):
        opportunity_id = self._create_market_opportunity(
            "Logística reversa municipal",
            "Municípios precisam organizar a coleta e destinação de resíduos pós-consumo.",
        )
        opportunity = opportunity_store.get_opportunity(self.conn, self.inv, opportunity_id)
        profile = market_discovery._opportunity_search_profile(opportunity)
        self.assertEqual(profile["family"], "generic")
        self.assertEqual(profile["cluster_ids"], [])
        self.assertEqual(profile["profile_id"], "unmapped_topic")
        self.assertEqual(profile["anchors"], {})

    def test_identidade_usa_marca_ou_dominio_em_vez_de_titulo_descritivo(self):
        generic_title = market_discovery._candidate_identity(
            "Accounts Payable Invoice Scanning Software", "echovera.ca",
        )
        self.assertEqual(generic_title["name"], "Echovera")
        self.assertEqual(generic_title["basis"], "domain_label")

        branded_title = market_discovery._candidate_identity(
            "Automated Payment Reconciliation Software | HighRadius", "highradius.com",
        )
        self.assertEqual(branded_title["name"], "HighRadius")
        self.assertEqual(branded_title["basis"], "title_brand_segment")
        self.assertIn("Reconciliation", branded_title["page_label"])

    def test_distingue_contas_a_pagar_de_contas_a_receber(self):
        opportunity = opportunity_store.get_opportunity(self.conn, self.inv, self.opportunity)
        profile = market_discovery._opportunity_search_profile(opportunity)
        ar_only = self.hit(
            "salesforce-ar", "https://salesforce.example/sales/invoice-automation",
            "Invoice Automation | Salesforce",
            "Invoice automation manages every invoice from creation to collection. "
            "The workflow routes, validates and processes customer invoices.",
        )
        self.assertEqual(
            market_discovery._classify_business_flow(
                f"{ar_only.title} {ar_only.text} {ar_only.url}", "invoice_processing",
            ),
            "accounts_receivable",
        )
        self.assertIsNone(market_discovery._candidate_relevance(ar_only, profile))

        ap = self.hit(
            "medius-ap", "https://medius.example/solutions/accounts-payable/invoice-capture",
            "Invoice Capture | Medius",
            "Accounts payable invoice capture with OCR and automated extraction of supplier invoices.",
        )
        relevance = market_discovery._candidate_relevance(ap, profile)
        self.assertIsNotNone(relevance)
        self.assertEqual(relevance["business_flow"], "accounts_payable")
        self.assertEqual(relevance["identity_candidate"], "Medius")
        self.assertEqual(relevance["page_type"], "solution")

    def test_pagina_repetida_nao_cria_duas_interpretacoes_para_mesma_oportunidade(self):
        competitor_id = competitor_store.add_competitor(
            self.conn, investigation_id=self.inv, name="Acme", domain="acme.example",
        )["competitor"]["id"]
        queries = market_discovery.build_discovery_queries(
            self.conn, self.inv, self.opportunity, max_queries=1,
        )
        hit = self.hit(
            "single-page", "https://acme.example/product/invoice-capture",
            "Invoice Capture | Acme", "Accounts payable invoice capture with OCR software.",
        )
        from intel import search_store
        from intel.hn_search import SearchResult
        run = search_store.save_run(self.conn, SearchResult(
            provider="tavily", query=queries[0]["query"], params={}, total=1, hits=(hit,),
        ), self.inv)
        document_id = self.conn.execute(
            "SELECT id FROM search_document WHERE provider='tavily' AND external_id=?",
            (hit.external_id,),
        ).fetchone()["id"]
        evidence_id = criar_evidencia(
            self.conn, investigation_id=self.inv, document_id=document_id,
            excerpt=hit.text, evidence_type="institutional_information",
            review_status="needs_review",
        )
        competitor_store.add_relation_evidence(
            self.conn, investigation_id=self.inv, competitor_id=competitor_id,
            evidence_id=evidence_id, relation="supports",
            rationale="Evidência de teste para a página.",
        )
        arguments = dict(
            investigation_id=self.inv, opportunity_id=self.opportunity,
            competitor_id=competitor_id, document_id=document_id,
            page_type="feature", business_flow="accounts_payable",
            identity_candidate="Acme", identity_basis="title_brand_segment",
            page_label="Invoice Capture", relevance_score=90,
            rationale="Página de teste.",
        )
        first = competitor_store.add_discovered_page(self.conn, **arguments)
        arguments["relevance_score"] = 95
        second = competitor_store.add_discovered_page(self.conn, **arguments)
        self.assertEqual(first, second)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM competitor_page").fetchone()[0], 1,
        )
        self.assertEqual(
            self.conn.execute("SELECT relevance_score FROM competitor_page WHERE id=?", (first,)).fetchone()[0],
            95,
        )

    def test_reprocessamento_local_reusa_resultados_sem_rede_e_filtra_ar(self):
        ap = self.hit(
            "saved-ap", "https://echovera.example/accounts-payable-invoice-scanning-software",
            "Accounts Payable Invoice Scanning Software",
            "Accounts payable invoice scanning software uses OCR to capture supplier invoice data.",
        )
        ar = self.hit(
            "saved-ar", "https://salesforce.example/sales/invoice-automation",
            "Invoice Automation | Salesforce",
            "Invoice automation manages invoices from creation to collection and automates customer billing.",
        )
        result = SearchResult(
            provider="tavily", query="historical invoice discovery",
            params={"limit": 8, "market_discovery": {
                "opportunity_id": self.opportunity,
                "query_kind": "product_search",
                "target_competitor_id": None,
            }},
            total=2, hits=(ap, ar),
        )
        search_store.save_run(self.conn, result, self.inv)
        evidence_by_id = {}
        for hit in (ap, ar):
            document_id = self.conn.execute(
                "SELECT id FROM search_document WHERE provider='tavily' AND external_id=?",
                (hit.external_id,),
            ).fetchone()["id"]
            evidence_by_id[hit.external_id] = criar_evidencia(
                self.conn, investigation_id=self.inv, document_id=document_id,
                excerpt=hit.text, evidence_type="institutional_information",
                context="Resultado de busca web Tavily; categoria da consulta: product_search.",
                review_status="needs_review",
            )
        existing_competitor = competitor_store.add_competitor(
            self.conn, investigation_id=self.inv, name="Echovera", domain="echovera.example",
        )["competitor"]["id"]
        competitor_store.add_relation_evidence(
            self.conn, investigation_id=self.inv, competitor_id=existing_competitor,
            evidence_id=evidence_by_id["saved-ap"], relation="contradicts",
            rationale="Contraevidência humana já registrada antes do reprocessamento.",
        )

        with mock.patch(
            "intel.competitors.market_discovery.tavily_search.search",
            side_effect=AssertionError("reprocessamento local não pode chamar Tavily"),
        ):
            summary = market_discovery.reprocess_saved_discovery(
                self.conn, self.inv, self.opportunity,
            )

        self.assertEqual(summary["runs_processed"], 1)
        self.assertEqual(summary["documents_processed"], 2)
        self.assertEqual(summary["pages_recorded"], 1)
        self.assertEqual(summary["filtered"], 1)
        self.assertEqual(summary["missing_evidence"], 0)
        self.assertEqual(len(summary["candidates"]), 1)
        self.assertEqual(summary["candidates"][0]["identity_candidate"], "Echovera")
        self.assertEqual(summary["candidates"][0]["business_flow"], "accounts_payable")
        relations = self.conn.execute(
            """SELECT cle.relation FROM competitor_link_evidence cle
                 JOIN investigation_competitor ic
                   ON ic.id=cle.relation_id AND ic.investigation_id=cle.investigation_id
                WHERE ic.investigation_id=? AND ic.competitor_id=? AND cle.evidence_id=?""",
            (self.inv, existing_competitor, evidence_by_id["saved-ap"]),
        ).fetchall()
        self.assertEqual([row["relation"] for row in relations], ["contradicts"])
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM usage_event WHERE provider='tavily'").fetchone()[0],
            0,
        )

    def test_candidatos_sao_ordenados_por_aderencia_e_nao_ordem_de_insercao(self):
        queries = market_discovery.build_discovery_queries(
            self.conn, self.inv, self.opportunity, max_queries=1,
        )
        responses = [self.result(queries[0]["query"], [
            self.hit("weak", "https://weak.example/product", "Invoice Automation", "Invoice automation software for businesses." , 50),
            self.hit("strong", "https://strong.example/product/invoice-capture", "Strong Invoice Capture", "OCR document capture and automated invoice data extraction for accounts payable software." , 90),
        ])]
        with mock.patch("intel.competitors.market_discovery.tavily_search.search", side_effect=responses):
            summary = market_discovery.execute_competitor_discovery(
                self.conn, self.inv, self.opportunity, max_queries=1, max_results=5,
                environ=self.environ,
            )
        self.assertEqual(len(summary["candidate_ids"]), 2)
        self.assertEqual(summary["candidate_ids"][0], summary["candidate_rankings"][0]["competitor_id"])
        self.assertEqual(summary["candidate_rankings"][0]["domain"], "strong.example")
        self.assertGreater(summary["candidate_rankings"][0]["score"], summary["candidate_rankings"][1]["score"])

    def test_profile_research_cria_fatos_candidate_somente_para_dominio_oficial(self):
        competitor_id = competitor_store.add_competitor(
            self.conn, investigation_id=self.inv, name="Acme", domain="acme.example",
        )["competitor"]["id"]
        queries = market_discovery.build_profile_queries(self.conn, self.inv, competitor_id, max_queries=2)
        responses = [
            self.result(queries[0]["query"], [
                self.hit("feat", "https://www.acme.example/features", "Acme Features",
                         "Acme provides automatic invoice capture and integrations."),
                self.hit("review", "https://reviews.example/acme", "Acme review",
                         "Users say Acme invoice automation is useful."),
            ]),
            self.result(queries[1]["query"], [
                self.hit("price", "https://www.acme.example/pricing", "Acme Pricing",
                         "Acme plans begin at 49 BRL per month."),
            ]),
        ]
        with mock.patch("intel.competitors.market_discovery.tavily_search.search", side_effect=responses):
            summary = market_discovery.execute_competitor_research(
                self.conn, self.inv, competitor_id, max_queries=2, max_results=5,
                environ=self.environ,
            )
        self.assertEqual(len(summary["fact_ids"]), 2)
        facts = competitor_store.list_facts(self.conn, self.inv, competitor_id)
        self.assertEqual({item["attribute"] for item in facts}, {"feature", "pricing"})
        self.assertTrue(all(item["review_status"] == "candidate" for item in facts))
        review_evidence = self.conn.execute(
            "SELECT count(*) FROM competitor_link_evidence WHERE relation='context'"
        ).fetchone()[0]
        self.assertEqual(review_evidence, 1)

    def test_sem_dominio_nao_pode_fazer_pesquisa_de_perfil(self):
        competitor_id = competitor_store.add_competitor(
            self.conn, investigation_id=self.inv, name="Sem domínio",
        )["competitor"]["id"]
        with self.assertRaisesRegex(market_discovery.MarketDiscoveryError, "não possui domínio"):
            market_discovery.build_profile_queries(self.conn, self.inv, competitor_id)

    def test_dominios_de_diretorios_nao_viram_concorrentes(self):
        self.assertTrue(market_discovery._is_excluded_domain("g2.com"))
        self.assertTrue(market_discovery._is_excluded_domain("sub.reddit.com"))
        self.assertFalse(market_discovery._is_excluded_domain("vendor.com.br"))


if __name__ == "__main__":
    unittest.main()

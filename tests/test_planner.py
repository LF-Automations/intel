import unittest

from intel.hn_search import QUERY_MAX
from intel.planner import FACETS, PlannerError, build_plan
from intel.planner.quality import run_benchmark


class TestPlanner(unittest.TestCase):
    def test_decompoe_pequenas_empresas_em_problemas_concretos(self):
        plan = build_plan("Problemas operacionais de pequenas empresas brasileiras")
        self.assertEqual(plan["plan_version"], "5.0")
        self.assertEqual(plan["decomposition"]["profile_id"], "small_business_operations")
        self.assertEqual(
            plan["decomposition"]["problem_clusters"],
            ["billing_finance", "inventory_orders", "customer_channels", "manual_workflows"],
        )
        self.assertEqual(plan["query_count"], 12)
        self.assertEqual(plan["query_strategy"]["broad_queries"], 9)
        self.assertEqual(plan["query_strategy"]["deep_queries"], 3)
        self.assertEqual(plan["quality_review"]["status"], "ready")
        self.assertEqual(plan["quality_review"]["duplicate_query_count"], 0)
        self.assertTrue(all(
            set(plan["decomposition"]["problem_clusters"]).issubset(set(clusters))
            for clusters in plan["quality_review"]["clusters_by_provider"].values()
        ))

    def test_fontes_recebem_consultas_especificas_intercaladas_por_cluster(self):
        plan = build_plan(
            "Problemas operacionais de pequenas empresas brasileiras",
            sources=("github_issues", "stackexchange"),
        )
        self.assertEqual(plan["query_count"], 8)
        self.assertEqual(plan["query_strategy"]["counts_by_provider"], {
            "github_issues": 4, "stackexchange": 4,
        })
        self.assertEqual(
            [(item["provider"], item["problem_cluster_id"]) for item in plan["queries"][:6]],
            [
                ("github_issues", "billing_finance"),
                ("stackexchange", "billing_finance"),
                ("github_issues", "inventory_orders"),
                ("stackexchange", "inventory_orders"),
                ("github_issues", "customer_channels"),
                ("stackexchange", "customer_channels"),
            ],
        )
        self.assertEqual(
            [item["query"] for item in plan["queries"] if item["provider"] == "github_issues"],
            ["invoice reconciliation", "inventory management", "WhatsApp API webhook", "manual data entry automation"],
        )
        stack_queries = [item for item in plan["queries"] if item["provider"] == "stackexchange"]
        self.assertTrue(all(item["source_options"]["site"] == "pt.stackoverflow" for item in stack_queries))
        self.assertTrue(all(item["language"] == "pt" for item in stack_queries))

    def test_consultas_nao_repetem_apenas_o_publico_alvo(self):
        plan = build_plan("Problemas operacionais de pequenas empresas brasileiras")
        for item in plan["queries"]:
            self.assertNotIn("small business", item["query"].casefold())
            self.assertNotIn("pequenas empresas", item["query"].casefold())
            self.assertTrue(item["problem_cluster_id"])
            self.assertTrue(item["source_fit"])
        self.assertEqual({item["language"] for item in plan["queries"]}, {"pt", "en"})

    def test_automacao_ampla_para_pequenas_empresas_usa_perfil_geral(self):
        expected_clusters = [
            "billing_finance", "inventory_orders", "customer_channels", "manual_workflows",
        ]
        for brief in (
            "Automação de processos em pequenas empresas brasileiras",
            "Automação administrativa em pequenas empresas",
        ):
            with self.subTest(brief=brief):
                plan = build_plan(brief)
                self.assertEqual(plan["decomposition"]["profile_id"], "small_business_operations")
                self.assertEqual(plan["decomposition"]["problem_clusters"], expected_clusters)
                self.assertEqual(plan["query_count"], 12)
                self.assertEqual(plan["quality_review"]["status"], "ready")

    def test_automacao_de_planilhas_e_entrada_manual_permanece_especifica(self):
        plan = build_plan(
            "Automação de planilhas e entrada manual de dados",
            sources=("github_issues", "stackexchange"),
        )
        self.assertEqual(plan["decomposition"]["profile_id"], "problem_specific")
        self.assertEqual(plan["decomposition"]["problem_clusters"], ["manual_workflows"])

    def test_automacao_de_processos_sem_publico_nao_infere_pequenas_empresas(self):
        plan = build_plan("Automação de processos", sources=("github_issues", "stackexchange"))
        self.assertEqual(plan["decomposition"]["profile_id"], "unmapped_topic")
        self.assertEqual(plan["decomposition"]["problem_clusters"], ["unmapped_topic"])

    def test_problema_especifico_nao_abre_clusters_que_nao_foram_mencionados(self):
        plan = build_plan(
            "Cobrança e faturamento para prestadores de serviços",
            sources=("github_issues", "stackexchange"),
        )
        self.assertEqual(plan["decomposition"]["profile_id"], "problem_specific")
        self.assertEqual(plan["decomposition"]["problem_clusters"], ["billing_finance"])
        self.assertEqual(plan["query_count"], 4)
        self.assertNotIn("inventory_orders", {q["problem_cluster_id"] for q in plan["queries"]})
        self.assertEqual({q["stage"] for q in plan["queries"]}, {"broad", "deep"})

    def test_aws_orphaned_ebs_gera_consultas_de_cloud_sem_ruido_de_smb(self):
        plan = build_plan(
            "AWS orphaned EBS volumes e Elastic IPs abandonados",
            sources=("github_issues", "stackexchange"),
        )
        self.assertEqual(plan["decomposition"]["problem_clusters"], ["cloud_resource_hygiene"])
        self.assertEqual(plan["query_count"], 4)
        self.assertIn("unattached EBS volume", [q["query"] for q in plan["queries"]])
        self.assertTrue(all("business" not in q["query"].casefold() for q in plan["queries"]))
        serverfault = [q for q in plan["queries"] if q["provider"] == "stackexchange"]
        self.assertTrue(all(q["source_options"]["site"] == "serverfault" for q in serverfault))

    def test_tema_nao_mapeado_preserva_termos_e_pede_revisao(self):
        plan = build_plan("Logística reversa municipal", sources=("github_issues", "stackexchange"))
        self.assertEqual(plan["decomposition"]["profile_id"], "unmapped_topic")
        self.assertEqual(plan["decomposition"]["problem_clusters"], ["unmapped_topic"])
        self.assertEqual(plan["quality_review"]["status"], "review")
        self.assertEqual(plan["query_count"], 12)
        self.assertEqual(plan["queries"][0]["query"], "Logística reversa municipal problemas dificuldades")
        self.assertEqual(
            {item["dimension_id"] for item in plan["queries"]},
            {"problems_and_impacts", "workflows_and_processes", "current_solutions",
             "competitors_and_substitutes", "adoption_and_integration", "counterevidence_and_risks"},
        )
        stack = next(q for q in plan["queries"] if q["provider"] == "stackexchange")
        self.assertEqual(stack["source_options"]["site"], "pt.stackoverflow")
        self.assertEqual(stack["language"], "pt")
        self.assertIn("não classificado", plan["decomposition"]["confidence_label"])

    def test_consultas_respeitam_limites_dos_provedores(self):
        for brief in (
            "Problemas operacionais de pequenas empresas brasileiras",
            "Cobrança e faturamento para prestadores de serviços",
            "AWS orphaned EBS volumes e Elastic IPs abandonados",
        ):
            plan = build_plan(brief)
            for item in plan["queries"]:
                if item["provider"] == "hn_algolia":
                    self.assertLessEqual(len(item["query"]), QUERY_MAX)
                self.assertLessEqual(len(item["query"]), 180)
                self.assertGreaterEqual(item["limit"], 1)
                self.assertLessEqual(item["limit"], 50)
        self.assertTrue(FACETS)  # catálogo legado permanece disponível para consumidores antigos

    def test_termo_desconhecido_nao_recebe_traducao_inventada(self):
        plan = build_plan("Logística reversa municipal")
        self.assertIsNone(plan["query_strategy"]["topic_anchor_en"])
        self.assertEqual(plan["query_strategy"]["broad_queries"], 12)
        self.assertEqual(plan["query_strategy"]["deep_queries"], 6)
        self.assertTrue(all(q["language"] == "pt" for q in plan["queries"]))

    def test_fontes_podem_ser_selecionadas_e_ficam_no_plano(self):
        plan = build_plan("AWS orphaned EBS volumes", sources=("github_issues", "stackexchange"))
        self.assertEqual(set(plan["providers"]), {"github_issues", "stackexchange"})
        self.assertEqual(plan["query_strategy"]["counts_by_provider"], {
            "github_issues": 2, "stackexchange": 2,
        })
        self.assertTrue(all(q["provider"] != "hn_algolia" for q in plan["queries"]))

    def test_fonte_desconhecida_e_recusada(self):
        with self.assertRaisesRegex(PlannerError, "Fontes sem coletor"):
            build_plan("AWS", sources=("desconhecida",))

    def test_mesma_entrada_produz_plano_identico_e_hash_estavel(self):
        args = {
            "brief": "Cobrança e faturamento para prestadores de serviços",
            "since": "2025-01-01",
            "until": "2026-11-11",
            "date_mode": "strict",
        }
        primeiro = build_plan(**args)
        segundo = build_plan(**args)
        self.assertEqual(primeiro, segundo)
        self.assertEqual(len(primeiro["plan_hash"]), 64)

    def test_preserva_briefing_e_filtros_temporais(self):
        plan = build_plan(
            "Pequenas empresas brasileiras",
            since="2025-01-01",
            until="2026-11-11",
            date_mode="priority",
            investigation_id=42,
        )
        self.assertEqual(plan["brief"], "Pequenas empresas brasileiras")
        self.assertEqual(plan["investigation_id"], 42)
        self.assertEqual(plan["temporal_filter"], {
            "since": "2025-01-01",
            "until": "2026-11-11",
            "date_mode": "priority",
        })

    def test_inclui_limitacoes_metodologicas_e_decomposicao_curada(self):
        plan = build_plan("Gestão de estoque no varejo")
        texto = " ".join(plan["limitations"])
        self.assertIn("catálogo determinístico", texto)
        self.assertIn("não prova", texto)
        self.assertIn("não torna a amostra representativa", texto)
        self.assertIn("problem_clusters", plan)
        self.assertIn("quality_review", plan)

    def test_recusa_briefing_vazio_ou_invalido(self):
        for briefing in ("", "  ", None, "comando\x1b[31m", "x" * 1_001):
            with self.subTest(briefing=repr(briefing)):
                with self.assertRaises(PlannerError):
                    build_plan(briefing)

    def test_recusa_ancora_inutil_maior_que_o_limite_da_fonte(self):
        with self.assertRaises(PlannerError):
            build_plan("x" * 1_000, sources=("hn_algolia",))

    def test_recusa_periodo_invalido(self):
        with self.assertRaises(PlannerError):
            build_plan("Pagamentos", since="2025-02-30")
        with self.assertRaises(PlannerError):
            build_plan("Pagamentos", since="2026-01-01", until="2025-01-01")
        with self.assertRaises(PlannerError):
            build_plan("Pagamentos", date_mode="unknown")

    def test_recusa_limite_invalido(self):
        for limite in (0, 51, True, "10"):
            with self.subTest(limite=limite):
                with self.assertRaises(PlannerError):
                    build_plan("Pagamentos", results_per_query=limite)

    def test_recusa_id_de_investigacao_invalido(self):
        for identificador in (0, -1, True, "1"):
            with self.subTest(identificador=identificador):
                with self.assertRaises(PlannerError):
                    build_plan("Pagamentos", investigation_id=identificador)

    def test_plano_mantem_hash_e_nao_faz_requisicao(self):
        plan = build_plan("Automação administrativa")
        self.assertEqual(plan["provider"], "hn_algolia")
        self.assertEqual(plan["plan_version"], "5.0")
        self.assertEqual(set(plan["providers"]), {"hn_algolia", "github_issues", "stackexchange"})
        self.assertIn("github_issues", {q["provider"] for q in plan["queries"]})
        self.assertEqual(plan["query_strategy"]["unique_query_count"], plan["query_count"])

    def test_benchmark_offline_cobre_casos_de_regressao(self):
        result = run_benchmark()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["summary"], {"passed": 22, "failed": 0, "total": 22, "curated_decomposition_cases": 10, "generic_research_contract_cases": 12})
        self.assertIn("não mede relevância real", result["interpretation"])

    def test_pontuacao_nao_impede_detectar_multiplos_problemas(self):
        plan = build_plan("Cobrança, faturamento e atendimento via WhatsApp")
        self.assertEqual(
            set(plan["decomposition"]["problem_clusters"]),
            {"billing_finance", "customer_channels"},
        )

    def test_aliases_financeiros_adicionais_sao_reconhecidos(self):
        for brief in ("Fluxo de caixa para pequenas empresas", "Notas fiscais e boletos"):
            with self.subTest(brief=brief):
                plan = build_plan(brief)
                self.assertIn("billing_finance", plan["decomposition"]["problem_clusters"])

    def test_alias_de_recursos_cloud_sem_uso_e_reconhecido(self):
        plan = build_plan("Unused AWS resources")
        self.assertEqual(plan["decomposition"]["problem_clusters"], ["cloud_resource_hygiene"])

    def test_site_stackexchange_corresponde_ao_idioma(self):
        portuguese = build_plan("Logística reversa municipal", sources=("stackexchange",))
        english = build_plan("Municipal reverse logistics", sources=("stackexchange",))
        self.assertEqual(portuguese["queries"][0]["source_options"]["site"], "pt.stackoverflow")
        self.assertEqual(english["queries"][0]["source_options"]["site"], "stackoverflow")
        self.assertTrue(portuguese["quality_review"]["source_language_alignment"])
        self.assertTrue(english["quality_review"]["source_language_alignment"])

    def test_revisao_estrutural_detecta_publico_alvo_com_palavras_extras(self):
        from intel.planner.core import _quality_review
        from intel.planner.discovery import decompose_brief
        decomposition = decompose_brief("small business")
        query = {
            "query_id": "Q01", "provider": "github_issues", "query": "small business owners",
            "source_options": {}, "problem_cluster_id": "billing_finance",
            "intent": "problem_discovery", "source_fit": "issues públicas",
        }
        review = _quality_review([query], decomposition, ["github_issues"])
        self.assertEqual(review["status"], "review")
        self.assertEqual(review["audience_only_query_ids"], ["Q01"])


    def test_contrato_de_pesquisa_tem_dez_dimensoes_e_explicita_lacunas(self):
        plan = build_plan("Gestão de clínicas veterinárias")
        contract = plan["market_research_plan"]
        self.assertEqual(contract["schema"], "intel.market_research_plan")
        self.assertEqual(contract["schema_version"], "1.0")
        self.assertEqual(len(contract["research_dimensions"]), 10)
        self.assertEqual(contract["input"]["geography"], None)
        self.assertEqual(contract["market_discovery"]["actual_segments"], [])
        self.assertTrue(contract["execution_readiness"]["requires_additional_source_connectors"])
        self.assertIn("pricing_and_business_models", contract["execution_readiness"]["uncovered_dimensions"])
        self.assertTrue(all(item["evidence_status"] == "unverified_hypothesis"
                            for item in contract["problem_hypotheses"]))

    def test_tema_generico_cria_consultas_por_dimensao_sem_inventar_clusters(self):
        plan = build_plan("Gestão de clínicas veterinárias")
        self.assertEqual(plan["decomposition"]["profile_id"], "unmapped_topic")
        self.assertEqual(plan["query_count"], 18)
        self.assertEqual(plan["query_strategy"]["counts_by_provider"], {
            "hn_algolia": 6, "github_issues": 6, "stackexchange": 6,
        })
        self.assertEqual(len({item["dimension_id"] for item in plan["queries"]}), 6)
        self.assertEqual(len({item["query_id"] for item in plan["queries"]}), 18)
        self.assertTrue(all(item["problem_cluster_id"] == "unmapped_topic" for item in plan["queries"]))

    def test_enriquecimento_semantico_nao_e_fingido(self):
        plan = build_plan("Developer productivity and code review automation")
        contract = plan["market_research_plan"]
        self.assertEqual(contract["input"]["language"], "en")
        self.assertEqual(contract["planning"]["semantic_enrichment"], "not_used")
        self.assertTrue(contract["planning"]["semantic_enrichment_required"])
        self.assertEqual(contract["market_discovery"]["actual_segments"], [])

    def test_fallback_respeita_limites_e_preserva_termo_original(self):
        plan = build_plan("Gestão de clínicas veterinárias")
        for item in plan["queries"]:
            limit = {"hn_algolia": 80, "github_issues": 180, "stackexchange": 100}[item["provider"]]
            self.assertLessEqual(len(item["query"]), limit)
            self.assertTrue(item["query"].casefold().startswith("gestão clínicas veterinárias"))

    def test_plano_tematico_pode_ser_limitado_a_uma_fonte(self):
        plan = build_plan("Gestão de clínicas veterinárias", sources=("github_issues",))
        self.assertEqual(plan["query_count"], 6)
        self.assertEqual(plan["providers"], ["github_issues"])
        self.assertEqual(plan["query_strategy"]["counts_by_provider"]["github_issues"], 6)

    def test_metadados_de_rastreabilidade_estao_presentes_em_todas_as_tarefas(self):
        plan = build_plan("Pequenas empresas brasileiras")
        self.assertTrue(plan["quality_review"]["traceability_metadata_complete"])
        for item in plan["queries"]:
            self.assertTrue(item["problem_cluster_id"])
            self.assertTrue(item["intent"])
            self.assertTrue(item["source_fit"])


if __name__ == "__main__":
    unittest.main()

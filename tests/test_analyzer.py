import json
import tempfile
import unittest
from pathlib import Path

from intel import analyzer, knowledge_store, search_store
from intel.db import connect
from intel.hn_search import SearchHit, SearchResult
from intel.investigations import criar
from intel.migrations import migrate


def salvar_documentos(conn, investigation_id, docs):
    hits = []
    for index, item in enumerate(docs, start=1):
        hits.append(SearchHit(
            external_id=str(item["id"]),
            kind=item.get("kind", "comment"),
            url=f"https://news.ycombinator.com/item?id={item['id']}",
            target_url=None,
            title=item.get("title", ""),
            text=item.get("text", ""),
            author=item.get("author", "tester"),
            published_at=item.get("published_at"),
            score=1,
        ))
    result = SearchResult(
        provider="hn_algolia", query="consulta de teste", params={},
        total=len(hits), hits=tuple(hits),
    )
    return search_store.save_run(conn, result, investigation_id)


class TestClassifier(unittest.TestCase):
    def test_identifica_relato_de_problema_em_portugues(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "", "text": "O processo manual é uma dificuldade para a equipe."
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["evidence_type"], "problem_report")
        self.assertIn("dificuldade", candidates[0]["matched_terms"])

    def test_identifica_reclamacao_de_produto(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "", "text": "The billing app has terrible service and unexpected fees."
        })
        types = {item["evidence_type"] for item in candidates}
        self.assertIn("product_complaint", types)

    def test_identifica_solicitacao_de_funcionalidade(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "", "text": "It would be nice if you could add an export feature."
        })
        self.assertEqual(candidates[0]["evidence_type"], "feature_request")

    def test_identifica_lancamento_e_autopromocao_em_trechos_distintos(self):
        candidates = analyzer.classify_document({
            "kind": "story", "title": "Show HN: A new invoicing app",
            "text": "I built this because manual invoicing was tedious."
        })
        types = {item["evidence_type"] for item in candidates}
        self.assertIn("product_launch", types)
        # Informar "I built this" é contexto de autoria, não promoção explícita.
        self.assertNotIn("self_promotion", types)

    def test_identifica_experiencia_positiva_e_negativa(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "",
            "text": "The old app was frustrating. The new workflow works well."
        })
        types = {item["evidence_type"] for item in candidates}
        self.assertIn("negative_experience", types)
        self.assertIn("positive_experience", types)

    def test_nega_existencia_de_problema_em_portugues_nao_gera_relato(self):
        candidates = analyzer.classify_document({
            "kind": "story", "title": "",
            "text": "Não temos problema com processo manual.",
        })
        self.assertFalse(any(item["evidence_type"] == "problem_report" for item in candidates))

    def test_negacao_de_consumo_de_tempo_em_ingles_nao_gera_experiencia_negativa(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "",
            "text": "It is not time-consuming to process these invoices.",
        })
        self.assertFalse(any(item["evidence_type"] == "negative_experience" for item in candidates))

    def test_negacao_depois_do_gatilho_nao_gera_relato_de_problema(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "",
            "text": "The manual process is not a problem for our team.",
        })
        self.assertFalse(any(item["evidence_type"] == "problem_report" for item in candidates))

    def test_negacao_dentro_de_expressao_de_falha_continua_sendo_problema(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "",
            "text": "Customers are not receiving invoices after payment.",
        })
        self.assertIn("problem_report", {item["evidence_type"] for item in candidates})

    def test_negacao_nao_se_estende_para_oracao_adversativa(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "",
            "text": "We have no problem with manual processing, but our workflow is difficult to manage.",
        })
        types = {item["evidence_type"] for item in candidates}
        self.assertIn("problem_report", types)

    def test_mencao_positiva_posterior_nao_e_descartada_com_primeira_negada(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "",
            "text": "We have no problem with the manual process, but the manual process is difficult to manage.",
        })
        self.assertIn("problem_report", {item["evidence_type"] for item in candidates})

    def test_not_only_nao_e_interpretado_como_negacao_do_gatilho(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "",
            "text": "The workflow is not only time-consuming but also expensive for our team.",
        })
        self.assertIn("negative_experience", {item["evidence_type"] for item in candidates})

    def test_nao_inventa_evidencia_para_texto_sem_sinal(self):
        self.assertEqual(analyzer.classify_document({
            "kind": "comment", "title": "Interesting discussion", "text": "Thanks for sharing."
        }), [])


    def test_cabecalho_problem_nao_vira_evidencia_isolada_e_preserva_paragrafo(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue", "title": "Integração WhatsApp",
            "text": "## Problema\n\nProdução sobe com WHATSAPP_PROVIDER=mock: não chegam leads pelo WhatsApp e alertas de SLA não saem.",
        })
        self.assertTrue(candidates)
        candidate = candidates[0]
        self.assertEqual(candidate["evidence_type"], "problem_report")
        self.assertIn("## Problema", candidate["excerpt"])
        self.assertIn("não chegam leads pelo WhatsApp", candidate["excerpt"])
        self.assertTrue(any("chegam" in term.casefold() for term in candidate["matched_terms"]))

    def test_heading_pain_point_fica_ligado_ao_contexto_do_problema(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "[IDEA] Streamline invoice handling through automation",
            "text": "### Problem / Pain Point\n\nManual invoice entry takes too much time. Extract invoice information automatically to reduce manual data entry.",
        })
        self.assertTrue(candidates)
        self.assertTrue(any("Problem / Pain Point" in item["excerpt"] for item in candidates))
        self.assertTrue(any("Manual invoice entry takes too much time" in item["excerpt"] for item in candidates))
        self.assertFalse(any("Extract invoice information automatically" in item["excerpt"] and
                             item["evidence_type"] == "problem_report" for item in candidates))
        self.assertTrue(any(item["content_kind"] == "project_or_idea_description" for item in candidates))


    def test_issue_de_webhook_retem_paragrafo_e_identifica_lacuna_de_funcionalidade(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "MCP: ferramentas get_webhook, set_webhook e test_webhook",
            "text": "## Problema\n\nA ponte já expõe o webhook em runtime. O servidor MCP Python não tem ferramentas para ler, gravar ou testar essa configuração.",
        })
        self.assertTrue(candidates)
        candidate = candidates[0]
        self.assertEqual(candidate["evidence_type"], "feature_request")
        self.assertIn("não tem ferramentas", candidate["excerpt"])
        self.assertIn("## Problema", candidate["excerpt"])
        self.assertEqual(candidate["theme"], "integration")

    def test_um_mesmo_trecho_nao_gera_duas_categorias_duplicadas(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "[IDEA] Streamline invoice handling",
            "text": "### Problem / Pain Point\n\nManual invoice entry takes too much time.",
        })
        self.assertEqual(len(candidates), 1)
        # Como o próprio título é uma ideia de projeto, o trecho não é
        # classificado como experiência negativa vivida.
        self.assertEqual(candidates[0]["evidence_type"], "problem_report")
        self.assertEqual(candidates[0]["theme"], "billing")

    def test_cabecalho_sem_conteudo_nao_cria_evidencia(self):
        candidates = analyzer.classify_document({
            "kind": "issue", "title": "Issue", "text": "## Problema\n\n## Contexto\n\n## Solução",
        })
        self.assertEqual(candidates, [])

    def test_pergunta_tecnica_nao_e_autopromocao(self):
        candidates = analyzer.classify_document({
            "provider": "stackexchange", "kind": "question",
            "title": "Como estruturar controle de estoque?",
            "text": "I am building an inventory application and I am struggling with the database model.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["content_kind"], "technical_implementation_question")
        self.assertNotIn("self_promotion", {item["evidence_type"] for item in candidates})

    def test_promocao_explicita_e_diferenciada_de_contexto_de_autoria(self):
        candidates = analyzer.classify_document({
            "kind": "story", "title": "A new invoicing tool",
            "text": "Check out my app and sign up for my new product today.",
        })
        self.assertIn("self_promotion", {item["evidence_type"] for item in candidates})
        self.assertTrue(any(item["content_kind"] == "promotional_content" for item in candidates))

    def test_convite_comercial_e_classificado_como_conteudo_promocional(self):
        candidates = analyzer.classify_document({
            "kind": "story", "title": "A new invoicing tool",
            "text": "Get started today with our invoice automation product.",
        })
        self.assertIn("self_promotion", {item["evidence_type"] for item in candidates})
        self.assertTrue(all(item["content_kind"] == "promotional_content" for item in candidates))

    def test_trecho_longo_preserva_a_expressao_que_disparou_a_regra(self):
        before = "Introdução sem sinal. " * 100
        after = " Contexto adicional. " * 100
        text = before + "The manual invoice process is frustrating for our team." + after
        candidates = analyzer.classify_document({"kind": "comment", "title": "", "text": text})
        self.assertTrue(candidates)
        excerpt = candidates[0]["excerpt"]
        self.assertLessEqual(len(excerpt), 1200)
        self.assertIn("frustrating", excerpt.casefold())

    def test_hifen_e_pontuacao_sao_normalizados_na_busca(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "", "text": "This is a real pain-point for our operators.",
        })
        self.assertTrue(candidates)
        self.assertIn("problem_report", {item["evidence_type"] for item in candidates})

    def test_normaliza_acentos_sem_alterar_trecho_original(self):
        candidates = analyzer.classify_document({
            "kind": "comment", "title": "", "text": "Tenho dificuldade com a cobrança manual."
        })
        self.assertTrue(candidates)
        self.assertIn("dificuldade", candidates[0]["matched_terms"])
        self.assertIn("Tenho dificuldade", candidates[0]["excerpt"])

    def test_rotulos_de_links_markdown_nao_geram_reclamacao(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "Tracking: align with the roc-automation manual",
            "text": "## Testing `scripts/test_goldens.roc` stops at the first mismatch "
                    "and prints only `All N golden tests passed.` "
                    "([Report progress and results][test-report], "
                    "[Skip a broken case, visibly][test-skip])",
        })
        self.assertEqual(candidates, [])

    def test_links_de_referencia_sem_prosa_nao_criam_evidencia(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "Tracking: align with the roc-automation manual",
            "text": "## Testing ([Report progress and results][test-report], "
                    "[Skip a broken case, visibly][test-skip])",
        })
        self.assertEqual(candidates, [])

    def test_palavra_broken_em_contexto_de_planejamento_nao_e_reclamacao(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "Spike: Moped QA Automation",
            "text": "## Potential Deliverables - [x] A proposed epic broken into phases, "
                    "with the parts of the checklist each phase replaces",
        })
        self.assertEqual(candidates, [])

    def test_expressao_pode_ser_dentro_de_negacao_nao_e_hipotese(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "WhatsApp pela API oficial (Cloud API) com número dedicado",
            "text": "Um número usado na API sai do app do WhatsApp Business, por isso "
                    "não pode ser o mesmo da #9 se o Jefferson quiser continuar respondendo pelo celular.",
        })
        self.assertEqual(candidates, [])

    def test_experiencia_negativa_exige_indicio_de_vivencia_pessoal(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "[Nosprhite] XRPL Invoice Reconciliation Service",
            "text": "Problem: they receive payments on XRPL addresses but must manually "
                    "match each transaction to an invoice in their accounting system, "
                    "which is time-consuming and error-prone.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["evidence_type"], "problem_report")
        self.assertNotIn("negative_experience", {item["evidence_type"] for item in candidates})
        self.assertEqual(candidates[0]["context_scope"], "business_workflow")

    def test_ideia_de_projeto_nao_e_experiencia_negativa_confirmada(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "[IDEA] Streamline invoice handling through automation",
            "text": "### Problem / Pain Point Manual invoice entry takes too much time.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["evidence_type"], "problem_report")
        self.assertEqual(candidates[0]["content_kind"], "project_or_idea_description")
        self.assertEqual(candidates[0]["context_scope"], "business_workflow")

    def test_issue_de_implementacao_fica_separada_de_fluxo_empresarial(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "feat(whatsapp): integração real com WhatsApp Cloud API em produção",
            "text": "## Problema Produção sobe com `WHATSAPP_PROVIDER=mock` "
                    "(`setup-vercel.sh:87`): não chegam leads pelo WhatsApp e alertas de SLA/tarefas "
                    "não saem para os vendedores.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["evidence_type"], "problem_report")
        self.assertEqual(candidates[0]["context_scope"], "software_implementation")
        self.assertEqual(candidates[0]["content_kind"], "project_requirement")

    def test_issue_de_mcp_e_identificada_como_implementacao_de_software(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "MCP: ferramentas get_webhook, set_webhook e test_webhook",
            "text": "## Problema O servidor MCP Python não tem ferramentas para ler, gravar "
                    "ou testar essa configuração: um agente só descobre o estado por fora "
                    "do MCP, e não consegue conferir nem corrigir o destino.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["evidence_type"], "feature_request")
        self.assertEqual(candidates[0]["context_scope"], "software_implementation")
        self.assertEqual(candidates[0]["content_kind"], "project_requirement")

    def test_alteracao_de_dependencias_ci_e_implementacao_de_software(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "Tracking: align with the roc-automation manual",
            "text": "## Environment On `main` they are installed by `mlugg/setup-zig`, "
                    "`actions/setup-python` and `rustup` steps in `.github/workflows/tests.yaml` "
                    "and `release.yml`; #25 moves those steps to `.github/actions/setup-harness` "
                    "and its `Blueprint.roc` says the environment does not provide them.",
        })
        # "does not provide them" descreve o ambiente técnico; não é, sozinho,
        # uma solicitação de funcionalidade de usuário/cliente.
        self.assertEqual(candidates, [])

    def test_escopo_de_checklist_de_qa_e_processo_de_projeto(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "Spike: Moped QA Automation",
            "text": "## Context It has grown to 176 steps and is hard to keep up with.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["context_scope"], "project_process")
        self.assertEqual(candidates[0]["content_kind"], "project_requirement")


    def test_template_que_menciona_feature_request_nao_e_pedido_de_funcionalidade(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "✨🧑‍💻 - Preview a manual household task automation",
            "text": "### Is there an existing issue or feature request for this?",
        })
        self.assertEqual(candidates, [])

    def test_rotulo_feature_request_com_pedido_concreto_continua_valido(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "Feature request: invoice export",
            "text": "Feature request: please add CSV export for invoice records.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["evidence_type"], "feature_request")

    def test_nome_de_atividade_com_complaint_nao_e_reclamacao_de_produto(self):
        candidates = analyzer.classify_document({
            "provider": "github_issues", "kind": "issue",
            "title": "Insurance Operations Automation",
            "text": "Complaint routing and service-request management",
        })
        self.assertEqual(candidates, [])

    def test_duvida_tecnica_com_does_not_work_nao_e_product_complaint(self):
        candidates = analyzer.classify_document({
            "provider": "stackexchange", "kind": "question",
            "title": "Extract tables from website with dynamic content with R",
            "text": "Using rvest read_html() function directly doesn't work:",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["evidence_type"], "problem_report")
        self.assertEqual(candidates[0]["content_kind"], "technical_implementation_question")
        self.assertEqual(candidates[0]["context_scope"], "software_implementation")
        self.assertNotIn("product_complaint", {item["evidence_type"] for item in candidates})

    def test_pergunta_de_arquitetura_stackexchange_e_escopo_tecnico(self):
        candidates = analyzer.classify_document({
            "provider": "stackexchange", "kind": "question",
            "title": "Hexagonal Architecture: How to orchestrate complex business workflows?",
            "text": "I'm implementing a complex business workflow using Hexagonal Architecture, but I'm struggling with how to properly orchestrate.",
        })
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["content_kind"], "technical_implementation_question")
        self.assertEqual(candidates[0]["context_scope"], "software_implementation")


class TestAnalyzeInvestigation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = criar(
            self.conn, "Pesquisa de teste", since="2025-01-01",
            until="2026-12-31", date_mode="strict",
        )

    def test_cria_evidencia_candidata_rastreavel(self):
        salvar_documentos(self.conn, self.inv, [{
            "id": "a1", "title": "Problema com faturamento",
            "text": "O processo manual de faturamento consome muito tempo.",
            "published_at": "2026-03-02T10:00:00Z",
        }])
        result = analyzer.analyze_investigation(self.conn, self.inv)
        self.assertEqual(result["documents_examined"], 1)
        self.assertGreaterEqual(result["evidence_created"], 1)
        rows = analyzer.list_investigation_evidence(self.conn, self.inv)
        self.assertTrue(rows)
        self.assertTrue(all(row["review_status"] == "needs_review" for row in rows))
        self.assertTrue(all(row["analysis_run_id"] == result["analysis_run_id"] for row in rows))
        self.assertTrue(all(row["classification_method"] == "deterministic_lexical_rules" for row in rows))
        terms = json.loads(rows[0]["matched_terms_json"])
        self.assertTrue(terms)
        self.assertIn("news.ycombinator.com", rows[0]["url"])

    def test_reanalise_e_idempotente_e_nao_duplica_evidencias(self):
        salvar_documentos(self.conn, self.inv, [{
            "id": "a2", "title": "", "text": "Manual process is a pain point.",
            "published_at": "2026-03-02T10:00:00Z",
        }])
        first = analyzer.analyze_investigation(self.conn, self.inv)
        total = self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0]
        second = analyzer.analyze_investigation(self.conn, self.inv)
        self.assertGreater(first["evidence_created"], 0)
        self.assertEqual(second["evidence_created"], 0)
        self.assertEqual(second["evidence_existing"], first["evidence_created"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], total)

    def test_reanalise_atualiza_metadados_antigos_sem_alterar_revisao(self):
        text = "I find manual invoicing frustrating for our team."
        salvar_documentos(self.conn, self.inv, [{
            "id": "old-candidate", "title": "Manual invoicing", "text": text,
            "published_at": "2026-03-02T10:00:00Z",
        }])
        document_id = self.conn.execute(
            "SELECT document_id FROM search_hit WHERE external_id='old-candidate'"
        ).fetchone()["document_id"]
        old_id = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv, document_id=document_id,
            excerpt=text, evidence_type="problem_report", content_kind="unknown",
            context_scope="unknown", review_status="needs_review",
            classifier_name=analyzer.CLASSIFIER_NAME, classifier_version="1.1.0",
            classification_method="deterministic_lexical_rules", matched_terms=["manual process"],
        )

        result = analyzer.analyze_investigation(self.conn, self.inv)
        row = knowledge_store.obter_evidencia(self.conn, old_id)
        self.assertEqual(result["evidence_created"], 0)
        self.assertEqual(row["evidence_type"], "negative_experience")
        self.assertEqual(row["context_scope"], "business_workflow")
        self.assertEqual(row["classifier_version"], analyzer.CLASSIFIER_VERSION)
        self.assertEqual(row["review_status"], "needs_review")
        self.assertEqual(row["classification_current"], 1)

    def test_reanalise_marca_candidato_antigo_nao_reproduzido_sem_rejeitar(self):
        text = "## Testing ([Skip a broken case, visibly][test-skip])"
        salvar_documentos(self.conn, self.inv, [{
            "id": "old-false-positive", "title": "Tracking manual", "text": text,
            "published_at": "2026-03-02T10:00:00Z",
        }])
        document_id = self.conn.execute(
            "SELECT document_id FROM search_hit WHERE external_id='old-false-positive'"
        ).fetchone()["document_id"]
        old_id = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv, document_id=document_id,
            excerpt=text, evidence_type="product_complaint", review_status="needs_review",
            classifier_name=analyzer.CLASSIFIER_NAME, classifier_version="1.1.0",
            classification_method="deterministic_lexical_rules", matched_terms=["broken"],
        )

        result = analyzer.analyze_investigation(self.conn, self.inv)
        row = knowledge_store.obter_evidencia(self.conn, old_id)
        self.assertEqual(result["evidence_created"], 0)
        self.assertEqual(row["review_status"], "needs_review")
        self.assertEqual(row["classifier_version"], "1.1.0")
        self.assertEqual(row["classification_current"], 0)

    def test_reanalise_preserva_classificacao_de_evidencia_ja_aceita(self):
        text = "I find manual invoicing frustrating for our team."
        salvar_documentos(self.conn, self.inv, [{
            "id": "accepted-old", "title": "Manual invoicing", "text": text,
            "published_at": "2026-03-02T10:00:00Z",
        }])
        document_id = self.conn.execute(
            "SELECT document_id FROM search_hit WHERE external_id='accepted-old'"
        ).fetchone()["document_id"]
        old_id = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv, document_id=document_id,
            excerpt=text, evidence_type="problem_report", review_status="needs_review",
            classifier_name=analyzer.CLASSIFIER_NAME, classifier_version="1.1.0",
            classification_method="deterministic_lexical_rules", matched_terms=["manual process"],
        )
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, old_id, "accepted", confirm_current_source=True,
        )

        analyzer.analyze_investigation(self.conn, self.inv)
        row = knowledge_store.obter_evidencia(self.conn, old_id)
        self.assertEqual(row["evidence_type"], "problem_report")
        self.assertEqual(row["classifier_version"], "1.1.0")
        self.assertEqual(row["review_status"], "accepted")
        self.assertEqual(row["classification_current"], 1)

    def test_strict_exclui_documento_antigo_e_sem_data(self):
        salvar_documentos(self.conn, self.inv, [
            {"id": "old", "text": "Manual process is difficult.", "published_at": "2024-12-31T00:00:00Z"},
            {"id": "unknown", "text": "Manual process is difficult.", "published_at": None},
            {"id": "new", "text": "Manual process is difficult.", "published_at": "2026-01-01T00:00:00Z"},
        ])
        result = analyzer.analyze_investigation(self.conn, self.inv)
        self.assertEqual(result["documents_found"], 3)
        self.assertEqual(result["documents_excluded_temporal"], 2)
        self.assertEqual(result["documents_examined"], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], 1)

    def test_priority_preserva_documento_antigo_e_sem_data_com_limitacoes(self):
        self.conn.execute(
            "UPDATE investigation SET date_mode='priority' WHERE id=?", (self.inv,)
        )
        salvar_documentos(self.conn, self.inv, [
            {"id": "old2", "text": "Manual process is difficult.", "published_at": "2024-12-31T00:00:00Z"},
            {"id": "unknown2", "text": "Manual process is difficult.", "published_at": None},
        ])
        result = analyzer.analyze_investigation(self.conn, self.inv)
        self.assertEqual(result["documents_excluded_temporal"], 0)
        self.assertEqual(result["documents_examined"], 2)
        rows = analyzer.list_investigation_evidence(self.conn, self.inv)
        self.assertTrue(any("anterior ao período" in row["limitations"] for row in rows))
        self.assertTrue(any("Data de publicação desconhecida" in row["limitations"] for row in rows))

    def test_sem_documentos_informa_zero_sem_inferir_ausencia_de_dor(self):
        result = analyzer.analyze_investigation(self.conn, self.inv)
        self.assertEqual(result["documents_found"], 0)
        self.assertEqual(result["evidence_created"], 0)
        self.assertEqual(result["status"], "completed")

    def test_limite_de_documentos_e_respeitado(self):
        salvar_documentos(self.conn, self.inv, [
            {"id": str(i), "text": f"Manual process is difficult number {i}.",
             "published_at": "2026-01-01T00:00:00Z"} for i in range(5)
        ])
        result = analyzer.analyze_investigation(self.conn, self.inv, limit_documents=2)
        self.assertEqual(result["documents_examined"], 2)
        self.assertEqual(result["documents_truncated"], 3)

    def test_preserva_revisao_humana_ao_reanalisar(self):
        run = salvar_documentos(self.conn, self.inv, [{
            "id": "manual", "title": "", "text": "Manual process is a pain point.",
            "published_at": "2026-03-02T10:00:00Z",
        }])
        doc_id = self.conn.execute("SELECT document_id FROM search_hit WHERE run_id=?", (run,)).fetchone()[0]
        quote = "Manual process is a pain point."
        evidence_id = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv, document_id=doc_id,
            excerpt=quote, evidence_type="problem_report", review_status="needs_review",
        )
        knowledge_store.atualizar_revisao_evidencia(
            self.conn, evidence_id, "accepted", confirm_current_source=True,
        )
        result = analyzer.analyze_investigation(self.conn, self.inv)
        row = knowledge_store.obter_evidencia(self.conn, evidence_id)
        self.assertEqual(row["review_status"], "accepted")
        self.assertEqual(result["evidence_existing"], 1)

    def test_nao_permite_vincular_evidencia_a_execucao_de_outra_investigacao(self):
        other = criar(self.conn, "Outra investigação")
        with self.conn:
            run_id = self.conn.execute(
                "INSERT INTO analysis_run(investigation_id, classifier_name, classifier_version) "
                "VALUES (?, ?, ?)", (other, "test", "1")
            ).lastrowid
        doc_run = salvar_documentos(self.conn, self.inv, [{
            "id": "cross", "text": "Manual process is difficult.",
            "published_at": "2026-01-01T00:00:00Z",
        }])
        doc_id = self.conn.execute("SELECT document_id FROM search_hit WHERE run_id=?", (doc_run,)).fetchone()[0]
        with self.assertRaises(knowledge_store.KnowledgeError):
            knowledge_store.criar_evidencia(
                self.conn, investigation_id=self.inv, document_id=doc_id,
                excerpt="manual evidence", evidence_type="problem_report",
                analysis_run_id=run_id,
            )

    def test_valida_limites_e_investigacao_inexistente(self):
        with self.assertRaises(analyzer.AnalyzerError):
            analyzer.analyze_investigation(self.conn, 999)
        with self.assertRaises(analyzer.AnalyzerError):
            analyzer.analyze_investigation(self.conn, self.inv, limit_documents=0)


if __name__ == "__main__":
    unittest.main()

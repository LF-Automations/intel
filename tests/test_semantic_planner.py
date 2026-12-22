import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel import governance
from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate
from intel.orchestrator.store import create_run
from intel.planner.core import DEFAULT_SOURCES, build_plan
from intel.planner.semantic import (
    MODEL, PROVIDER, SemanticPlannerError, _schema, _validate_generated, enrich_plan,
)


def sample_generated(provider="hn_algolia"):
    queries = []
    if provider:
        queries.append({
            "dimension_id": "problems_and_impacts",
            "provider": provider,
            "query": "veterinary clinic management workflow problems",
            "language": "en",
            "tags": "both",
            "question": "Quais problemas de fluxo de trabalho aparecem em clínicas veterinárias?",
            "purpose": "Investigar problemas relatados, sem inferir prevalência.",
        })
    return {
        "market_interpretation": "Pesquisa sobre processos administrativos e clínicos em organizações veterinárias.",
        "candidate_segments": [{
            "name": "Clínicas veterinárias independentes",
            "description": "Organizações que oferecem atendimento veterinário e administram prontuários e agendas.",
            "possible_buyer_roles": ["proprietário", "gestor"],
            "why_investigate": "Pode haver diferenças de processos e ferramentas que precisam ser pesquisadas.",
        }],
        "workflow_hypotheses": [{
            "name": "Agendamento e atendimento",
            "actors": ["recepção", "profissional veterinário"],
            "steps": ["receber solicitação", "agendar", "registrar atendimento"],
            "digital_artifacts": ["agenda", "cadastro", "prontuário"],
            "opportunity_to_investigate": "Investigar sistemas atuais e possíveis lacunas.",
        }],
        "problem_hypotheses": [{
            "problem": "Informações de agenda e prontuário podem estar fragmentadas.",
            "affected_roles": ["recepção", "gestor"],
            "workflow": "Agendamento e registro de atendimento.",
            "possible_impacts": ["retrabalho", "dificuldade de acompanhamento"],
            "candidate_fit": "software_solvable_candidate",
            "fit_rationale": "Integração e registro digital podem apoiar esse fluxo, caso a dificuldade seja confirmada.",
            "validation_question": "Como as informações de agenda e prontuário são registradas hoje?",
        }],
        "research_questions": [{
            "dimension_id": "segments_and_buyers",
            "question": "Quem usa, escolhe e paga pelos sistemas de gestão clínica?",
            "purpose": "Distinguir usuário, influenciador e comprador.",
        }],
        "queries": queries,
        "unknowns": ["A distribuição real dos segmentos ainda precisa ser documentada."],
    }


def groq_response(generated):
    return {
        "model": MODEL,
        "choices": [{
            "finish_reason": "stop",
            "message": {"content": json.dumps(generated, ensure_ascii=False)},
        }],
        "usage": {"prompt_tokens": 500, "completion_tokens": 700, "total_tokens": 1200},
    }


class TestSemanticPlanner(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "intel.db"
        self.conn = connect(self.path)
        migrate(self.conn)
        self.investigation_id = criar(
            self.conn, "Pesquisa semântica", "Tema de mercado", since="2025-01-01",
            until="2025-12-31", date_mode="strict",
        )
        governance.set_enabled(self.conn, PROVIDER, True)

    def tearDown(self):
        self.conn.close()

    def test_enriquece_plano_com_hipoteses_nao_verificadas_e_hash_valido(self):
        plan = build_plan("Gestão de clínicas veterinárias", sources=DEFAULT_SOURCES,
                          investigation_id=self.investigation_id, results_per_query=7)
        generated = sample_generated()
        with mock.patch("intel.planner.semantic.safehttp.post_json", return_value=groq_response(generated)) as post:
            enriched = enrich_plan(
                self.conn, plan, investigation_id=self.investigation_id,
                environ={"GROQ_API_KEY": "test-key"},
            )
        self.assertEqual(enriched["semantic_enrichment"]["provider"], PROVIDER)
        self.assertEqual(enriched["semantic_enrichment"]["model"], MODEL)
        self.assertEqual(enriched["semantic_enrichment"]["query_tasks_added"], 1)
        self.assertEqual(enriched["query_count"], plan["query_count"] + 1)
        semantic_query = next(item for item in enriched["queries"] if item.get("scope_used") == "semantic_enrichment")
        self.assertEqual(semantic_query["limit"], 7)
        self.assertEqual(enriched["market_research_plan"]["market_discovery"]["actual_segments"], [])
        self.assertEqual(
            enriched["market_research_plan"]["market_discovery"]["candidate_segments"][0]["status"],
            "unverified_model_hypothesis",
        )
        self.assertTrue(all(item["not_a_finding"] for item in enriched["market_research_plan"]["problem_hypotheses"]))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM usage_event WHERE provider=?", (PROVIDER,)
        ).fetchone()[0], 1)
        call_payload = post.call_args.args[1]
        self.assertEqual(call_payload["model"], MODEL)
        self.assertEqual(call_payload["reasoning_effort"], "low")
        self.assertEqual(call_payload["max_completion_tokens"], 8192)
        self.assertTrue(call_payload["response_format"]["json_schema"]["strict"])
        encoded_prompt = json.dumps(call_payload["messages"], ensure_ascii=False)
        self.assertIn("Gestão de clínicas veterinárias", encoded_prompt)
        self.assertNotIn("search_document", encoded_prompt)
        # create_run também confere o hash completo, inclusive após enriquecer o plano.
        run_id = create_run(self.conn, self.investigation_id, enriched)
        self.assertGreater(run_id, 0)

    def test_sem_chave_nao_consume_cota_nem_chama_api(self):
        plan = build_plan("Tema genérico de software", sources=("hn_algolia",),
                          investigation_id=self.investigation_id)
        with mock.patch("intel.planner.semantic.safehttp.post_json") as post:
            with self.assertRaisesRegex(SemanticPlannerError, "GROQ_API_KEY"):
                enrich_plan(self.conn, plan, investigation_id=self.investigation_id, environ={})
        post.assert_not_called()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM usage_event").fetchone()[0], 0)

    def test_sem_autorizacao_nao_chama_api(self):
        governance.set_enabled(self.conn, PROVIDER, False)
        plan = build_plan("Tema genérico de software", sources=("hn_algolia",),
                          investigation_id=self.investigation_id)
        with mock.patch("intel.planner.semantic.safehttp.post_json") as post:
            with self.assertRaisesRegex(SemanticPlannerError, "não está autorizado"):
                enrich_plan(self.conn, plan, investigation_id=self.investigation_id,
                            environ={"GROQ_API_KEY": "test-key"})
        post.assert_not_called()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM usage_event").fetchone()[0], 0)

    def test_usa_apenas_provedores_com_capacidade_restante(self):
        plan = build_plan("Gestão de clínicas veterinárias", sources=DEFAULT_SOURCES,
                          investigation_id=self.investigation_id)
        schema = _schema({"hn_algolia": 3, "github_issues": 0, "stackexchange": 0})
        provider_schema = schema["properties"]["queries"]["items"]["properties"]["provider"]
        self.assertEqual(provider_schema["enum"], ["hn_algolia"])
        with self.assertRaisesRegex(SemanticPlannerError, "capacidade restante"):
            _validate_generated(sample_generated("github_issues"), {
                "hn_algolia": 3, "github_issues": 0, "stackexchange": 0,
            })

    def test_429_registra_cooldown_e_consume_cota_de_tentativa(self):
        from intel.safehttp import HttpStatusError
        plan = build_plan("Tema genérico de software", sources=("hn_algolia",),
                          investigation_id=self.investigation_id)
        with mock.patch("intel.planner.semantic.safehttp.post_json",
                        side_effect=HttpStatusError(429, "https://api.groq.com", {"Retry-After": "120"})):
            with self.assertRaisesRegex(SemanticPlannerError, "HTTP 429"):
                enrich_plan(self.conn, plan, investigation_id=self.investigation_id,
                            environ={"GROQ_API_KEY": "test-key"})
        self.assertGreaterEqual(governance.cooldown_remaining(self.conn, PROVIDER), 1)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM usage_event WHERE provider=?", (PROVIDER,)
        ).fetchone()[0], 1)

    def test_400_exibe_mensagem_da_api_sem_revelar_chave(self):
        from intel.safehttp import HttpStatusError
        plan = build_plan("Tema genérico de software", sources=("hn_algolia",),
                          investigation_id=self.investigation_id)
        body = json.dumps({
            "error": {"message": "Invalid schema near Bearer secret-test-key"}
        }).encode("utf-8")
        error = HttpStatusError(
            400, "https://api.groq.com", {"Content-Type": "application/json"}, body=body,
        )
        with mock.patch("intel.planner.semantic.safehttp.post_json", side_effect=error):
            with self.assertRaises(SemanticPlannerError) as ctx:
                enrich_plan(
                    self.conn, plan, investigation_id=self.investigation_id,
                    environ={"GROQ_API_KEY": "secret-test-key"},
                )
        self.assertIn("Invalid schema near Bearer [CHAVE REDIGIDA]", str(ctx.exception))
        self.assertNotIn("secret-test-key", str(ctx.exception))

    def test_400_sem_corpo_legivel_mantem_mensagem_segura(self):
        from intel.safehttp import HttpStatusError
        plan = build_plan("Tema genérico de software", sources=("hn_algolia",),
                          investigation_id=self.investigation_id)
        with mock.patch(
            "intel.planner.semantic.safehttp.post_json",
            side_effect=HttpStatusError(400, "https://api.groq.com"),
        ):
            with self.assertRaisesRegex(SemanticPlannerError, "sem mensagem JSON de erro legível"):
                enrich_plan(
                    self.conn, plan, investigation_id=self.investigation_id,
                    environ={"GROQ_API_KEY": "secret-test-key"},
                )

    def test_schema_semantico_sem_capacidade_exige_enum_sentinela(self):
        schema = _schema({"hn_algolia": 0, "github_issues": 0})
        provider_schema = schema["properties"]["queries"]["items"]["properties"]["provider"]
        self.assertEqual(provider_schema["enum"], ["__no_query_capacity__"])
        with self.assertRaisesRegex(SemanticPlannerError, "sem capacidade restante"):
            _validate_generated(sample_generated(), {"hn_algolia": 0, "github_issues": 0})

    def test_resposta_malformada_nao_vira_dado_do_plano(self):
        plan = build_plan("Tema genérico de software", sources=("hn_algolia",),
                          investigation_id=self.investigation_id)
        bad = sample_generated()
        bad["unknown_extra"] = "inventado"
        with mock.patch("intel.planner.semantic.safehttp.post_json", return_value=groq_response(bad)):
            with self.assertRaisesRegex(SemanticPlannerError, "Campos da resposta"):
                enrich_plan(self.conn, plan, investigation_id=self.investigation_id,
                            environ={"GROQ_API_KEY": "test-key"})


if __name__ == "__main__":
    unittest.main()

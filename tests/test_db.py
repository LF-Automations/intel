import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from intel.db import connect, default_db_path, schema_version, transaction
from intel.migrations import MIGRATIONS, migrate


class TestCaminho(unittest.TestCase):
    def test_variavel_intel_db_tem_prioridade(self):
        with mock.patch.dict(os.environ, {"INTEL_DB": "/tmp/x/meu.db"}):
            self.assertEqual(default_db_path(), Path("/tmp/x/meu.db"))

    def test_usa_xdg_data_home(self):
        env = {"XDG_DATA_HOME": "/tmp/xdg"}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("INTEL_DB", None)
            self.assertEqual(default_db_path(), Path("/tmp/xdg/intel/intel.db"))


class BancoTemporario(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "sub" / "teste.db")
        self.addCleanup(self.conn.close)


class TestConexao(BancoTemporario):
    def test_pragmas_ativos(self):
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_arquivo_do_banco_e_wal_tem_permissao_privada(self):
        nome = Path(self.conn.execute("PRAGMA database_list").fetchone()[2])
        self.assertEqual(nome.stat().st_mode & 0o777, 0o600)
        migrate(self.conn)
        with transaction(self.conn):
            self.conn.execute("INSERT INTO investigation(name) VALUES ('permissao')")
        for sufixo in ("-wal", "-shm"):
            auxiliar = Path(str(nome) + sufixo)
            if auxiliar.exists():
                self.assertEqual(auxiliar.stat().st_mode & 0o777, 0o600)

    def test_transacao_faz_rollback_em_erro(self):
        migrate(self.conn)
        with self.assertRaises(ValueError):
            with transaction(self.conn):
                self.conn.execute("INSERT INTO investigation(name) VALUES ('a')")
                raise ValueError("falha proposital")
        total = self.conn.execute("SELECT count(*) FROM investigation").fetchone()[0]
        self.assertEqual(total, 0)

    def test_transacao_confirma_no_sucesso(self):
        migrate(self.conn)
        with transaction(self.conn):
            self.conn.execute("INSERT INTO investigation(name) VALUES ('a')")
        total = self.conn.execute("SELECT count(*) FROM investigation").fetchone()[0]
        self.assertEqual(total, 1)


class TestMigracoes(BancoTemporario):
    def test_banco_novo_comeca_na_versao_zero(self):
        self.assertEqual(schema_version(self.conn), 0)

    def test_migrate_cria_schema_na_ultima_versao(self):
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        tabelas = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertIn("investigation", tabelas)

    def test_migrate_e_idempotente(self):
        migrate(self.conn)
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))

    def test_banco_de_versao_futura_e_recusado(self):
        self.conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
        with self.assertRaises(RuntimeError):
            migrate(self.conn)


class TestUpgradeV3ParaV11(BancoTemporario):
    def test_preserva_documentos_e_cria_catalogo_global(self):
        # Simula um banco já existente na versão 3 com uma busca salva.
        for versao, comandos in enumerate(MIGRATIONS[:3], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Legado')")
        self.conn.execute(
            "INSERT INTO search_run(provider, query, investigation_id, total_hits) "
            "VALUES ('hn_algolia', 'invoicing', 1, 1)")
        self.conn.execute(
            "INSERT INTO search_hit(run_id, external_id, kind, url, title) "
            "VALUES (1, '123', 'story', 'https://news.ycombinator.com/item?id=123', 'Título antigo')")
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        doc = self.conn.execute("SELECT * FROM search_document").fetchone()
        ocorrencia = self.conn.execute("SELECT document_id FROM search_hit").fetchone()
        self.assertEqual(doc["external_id"], "123")
        self.assertEqual(doc["title"], "Título antigo")
        self.assertEqual(ocorrencia["document_id"], doc["id"])
        self.assertIsNotNone(doc["source_id"])
        self.assertTrue(doc["content_hash"])
        self.assertTrue(doc["collected_at"])
        fonte = self.conn.execute(
            "SELECT canonical_key FROM research_source WHERE id=?", (doc["source_id"],)
        ).fetchone()
        self.assertEqual(fonte["canonical_key"], "news.ycombinator.com")
        encontrado = self.conn.execute(
            "SELECT rowid FROM search_document_fts WHERE search_document_fts MATCH 'Título'").fetchone()
        self.assertEqual(encontrado["rowid"], doc["id"])
        inv = self.conn.execute("SELECT since_date, until_date, date_mode FROM investigation").fetchone()
        self.assertEqual(tuple(inv), (None, None, "strict"))


class TestUpgradeV6ParaV11(BancoTemporario):
    def test_preserva_conhecimento_e_adiciona_tabelas_de_orquestracao(self):
        for versao, comandos in enumerate(MIGRATIONS[:6], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('V6 preservado')")
        self.conn.execute(
            "INSERT INTO research_source(canonical_key, name) VALUES ('example.test', 'example.test')"
        )
        self.conn.execute(
            "INSERT INTO search_document(provider, external_id, kind, url, source_id, collected_at, content_hash) "
            "VALUES ('hn_algolia', 'doc-1', 'story', 'https://example.test/1', 1, '2026-01-01T00:00:00Z', 'abc')"
        )
        self.conn.execute(
            "INSERT INTO evidence(investigation_id, document_id, excerpt, evidence_type, quote_hash) "
            "VALUES (1, 1, 'Trecho preservado', 'problem_report', 'quote-1')"
        )
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text) VALUES (1, 'Hipótese preservada')"
        )
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(self.conn.execute("SELECT excerpt FROM evidence WHERE id=1").fetchone()[0], "Trecho preservado")
        self.assertEqual(self.conn.execute("SELECT text FROM claim WHERE id=1").fetchone()[0], "Hipótese preservada")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertIn("orchestration_task_id", {
            row[1] for row in self.conn.execute("PRAGMA table_info(search_run)")
        })


class TestUpgradeV7ParaV11(BancoTemporario):
    def test_preserva_execucao_e_buscas_anteriores_ao_adicionar_vinculo(self):
        for versao, comandos in enumerate(MIGRATIONS[:7], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('V7 preservado')")
        self.conn.execute(
            "INSERT INTO orchestration_run(investigation_id, plan_hash, plan_json) VALUES (1, 'hash', '{}')"
        )
        self.conn.execute(
            "INSERT INTO orchestration_task(run_id, task_key, sequence, task_type, facet_id, facet, provider, query, result_limit, payload_json) "
            "VALUES (1, 'task-1', 1, 'hn_search', 'problem', 'Problemas', 'hn_algolia', 'consulta', 20, '{}')"
        )
        self.conn.execute(
            "INSERT INTO search_run(provider, query, investigation_id, total_hits) VALUES ('hn_algolia', 'busca antiga', 1, 0)"
        )
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM orchestration_run").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM orchestration_task").fetchone()[0], 1)
        existing = self.conn.execute("SELECT orchestration_task_id FROM search_run").fetchone()[0]
        self.assertIsNone(existing)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TestUpgradeV8ParaV11(BancoTemporario):
    def test_preserva_evidencias_e_adiciona_metadados_e_historico(self):
        for versao, comandos in enumerate(MIGRATIONS[:8], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('V8 preservado')")
        self.conn.execute(
            "INSERT INTO search_document(provider, external_id, kind, url) "
            "VALUES ('hn_algolia', 'legacy-v8', 'comment', 'https://news.ycombinator.com/item?id=1')"
        )
        self.conn.execute(
            "INSERT INTO evidence(investigation_id, document_id, excerpt, evidence_type, quote_hash) "
            "VALUES (1, 1, 'Trecho antigo', 'problem_report', 'legacy-hash')"
        )
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        row = self.conn.execute("SELECT * FROM evidence WHERE id=1").fetchone()
        self.assertEqual(row["excerpt"], "Trecho antigo")
        self.assertEqual(row["classifier_name"], "manual")
        self.assertEqual(row["classifier_version"], "manual")
        self.assertEqual(row["classification_method"], "manual")
        self.assertEqual(row["matched_terms_json"], "[]")
        self.assertIsNone(row["analysis_run_id"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM analysis_run").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_migracao_atual_e_idempotente(self):
        migrate(self.conn)
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM analysis_run").fetchone()[0], 0)


class TestUpgradeV9ParaV11(BancoTemporario):
    def test_cria_tabelas_competitivas_sem_perder_dados_anteriores(self):
        for versao, comandos in enumerate(MIGRATIONS[:9], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Fase 6 preservação')")
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text) VALUES (1, 'Alegação anterior preservada')"
        )
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(
            self.conn.execute("SELECT text FROM claim WHERE id=1").fetchone()[0],
            "Alegação anterior preservada",
        )
        tables = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        self.assertTrue({
            "competitor", "competitor_alias", "investigation_competitor",
            "competitor_link_evidence", "competitor_fact", "competitor_fact_evidence", "provider_cooldown",
        }.issubset(tables))
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TestUpgradeV10ParaV14(BancoTemporario):
    def test_adiciona_cooldown_persistente_sem_perder_schema_v10(self):
        for versao, comandos in enumerate(MIGRATIONS[:10], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.assertEqual(schema_version(self.conn), 10)
        self.assertIsNone(self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='provider_cooldown'"
        ).fetchone())

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(schema_version(self.conn), len(MIGRATIONS))
        tables = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        self.assertIn("provider_cooldown", tables)
        self.assertIn("evidence_review_event", tables)
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(evidence)")}
        self.assertIn("content_kind", columns)
        self.assertIn("context_scope", columns)
        self.assertIn("classification_current", columns)
        indexes = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        )}
        self.assertIn("idx_provider_cooldown_until", indexes)
        self.assertIn("idx_evidence_review_event_evidence", indexes)
        self.assertIn("idx_evidence_context_scope", indexes)
        self.assertIn("idx_evidence_classifier_current", indexes)
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))


class TestUpgradeV12ParaV14(BancoTemporario):
    def test_adiciona_escopo_sem_alterar_evidencia_existente(self):
        for versao, comandos in enumerate(MIGRATIONS[:12], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.assertEqual(schema_version(self.conn), 12)
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Banco v12')")
        self.conn.execute(
            "INSERT INTO search_document(provider, external_id, kind, url) "
            "VALUES ('github_issues', 'v12-doc', 'issue', 'https://github.com/example/repo/issues/12')"
        )
        self.conn.execute(
            "INSERT INTO evidence(investigation_id, document_id, excerpt, evidence_type, "
            "review_status, quote_hash) VALUES (1, 1, 'Trecho legado v12', 'problem_report', "
            "'needs_review', 'v12-quote')"
        )

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        evidence = self.conn.execute("SELECT * FROM evidence WHERE id=1").fetchone()
        self.assertEqual(evidence["excerpt"], "Trecho legado v12")
        self.assertEqual(evidence["context_scope"], "unknown")
        self.assertEqual(evidence["classification_current"], 1)
        self.assertEqual(schema_version(self.conn), len(MIGRATIONS))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM problem_cluster").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunity").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TestUpgradeV13ParaV14(BancoTemporario):
    def test_migracao_cria_cluster_e_trigger_sem_perder_claim_legada(self):
        for versao, comandos in enumerate(MIGRATIONS[:13], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.assertEqual(schema_version(self.conn), 13)
        self.conn.execute("INSERT INTO investigation(name) VALUES ('V13 preservado')")
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, claim_kind, status) "
            "VALUES (1, 'Claim legada', 'hypothesis', 'draft')"
        )

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.conn.execute(
            """INSERT INTO problem_cluster
               (investigation_id, claim_id, cluster_key, label, context_scope)
               VALUES (1, 1, 'claim legada', 'Claim legada', 'business_workflow')"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "UPDATE problem_cluster SET review_status='accepted' WHERE id=1"
            )
        self.assertEqual(self.conn.execute("SELECT text FROM claim WHERE id=1").fetchone()[0], "Claim legada")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TestUpgradeV11ParaV14(BancoTemporario):
    def test_preserva_cadeia_antiga_e_reabre_itens_sem_evidencia_aceita(self):
        for versao, comandos in enumerate(MIGRATIONS[:11], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('V11 preservado')")
        self.conn.execute(
            "INSERT INTO search_document(provider, external_id, kind, url) "
            "VALUES ('github_issues', 'legacy-v11', 'issue', 'https://github.com/example/repo/issues/1')"
        )
        self.conn.execute(
            "INSERT INTO evidence(investigation_id, document_id, excerpt, evidence_type, "
            "review_status, quote_hash) VALUES (1, 1, 'Trecho legado', 'problem_report', 'needs_review', 'legacy')"
        )
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, status) VALUES (1, 'Alegação antiga', 'supported')"
        )
        self.conn.execute(
            "INSERT INTO claim_evidence(claim_id, evidence_id, investigation_id, relation) "
            "VALUES (1, 1, 1, 'supports')"
        )
        self.conn.execute(
            "INSERT INTO conclusion(investigation_id, text, status) VALUES (1, 'Conclusão antiga', 'accepted')"
        )
        self.conn.execute(
            "INSERT INTO conclusion_claim(conclusion_id, claim_id, investigation_id, relation) "
            "VALUES (1, 1, 1, 'supports')"
        )

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        evidence = self.conn.execute("SELECT * FROM evidence WHERE id=1").fetchone()
        self.assertEqual(evidence["excerpt"], "Trecho legado")
        self.assertEqual(evidence["content_kind"], "unknown")
        self.assertEqual(evidence["context_scope"], "unknown")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM claim_evidence").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT status FROM claim WHERE id=1").fetchone()[0], "needs_review")
        self.assertEqual(self.conn.execute("SELECT status FROM conclusion WHERE id=1").fetchone()[0], "needs_review")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))

    def test_v12_trigger_bloqueia_nova_relacao_de_suporte_sem_aceitacao(self):
        migrate(self.conn)
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Trigger v12')")
        self.conn.execute(
            "INSERT INTO search_document(provider, external_id, kind, url) "
            "VALUES ('github_issues', 'trigger-doc', 'issue', 'https://github.com/example/repo/issues/2')"
        )
        from intel.source_versions import ensure_current_version
        with transaction(self.conn):
            source_version_id = ensure_current_version(self.conn, 1)
        self.conn.execute(
            "INSERT INTO evidence(investigation_id, document_id, excerpt, evidence_type, "
            "review_status, quote_hash, origin_version_id) "
            "VALUES (1, 1, 'Não revisado', 'problem_report', 'needs_review', 'trigger-quote', ?)"
            , (source_version_id,)
        )
        self.conn.execute("INSERT INTO claim(investigation_id, text) VALUES (1, 'Alegação')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO claim_evidence(claim_id, evidence_id, investigation_id, relation) "
                "VALUES (1, 1, 1, 'supports')"
            )


class TestTabelaInvestigation(BancoTemporario):
    def setUp(self):
        super().setUp()
        migrate(self.conn)

    def test_nome_unico_ignora_maiusculas(self):
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Fiscal')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO investigation(name) VALUES ('fiscal')")

    def test_status_invalido_e_recusado(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO investigation(name, status) VALUES ('x', 'qualquer')")

    def test_valores_padrao(self):
        self.conn.execute("INSERT INTO investigation(name) VALUES ('x')")
        linha = self.conn.execute("SELECT * FROM investigation").fetchone()
        self.assertEqual(linha["status"], "active")
        self.assertEqual(linha["description"], "")
        self.assertRegex(linha["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class TestUpgradeV14ParaV19(BancoTemporario):
    def test_cria_oportunidade_vinculada_a_conclusao_e_cluster_sem_perder_v14(self):
        for versao, comandos in enumerate(MIGRATIONS[:14], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('V14 preservado')")
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, claim_kind, status) "
            "VALUES (1, 'Problema preservado', 'hypothesis', 'draft')"
        )
        self.conn.execute(
            """INSERT INTO problem_cluster
               (investigation_id, claim_id, cluster_key, label, context_scope)
               VALUES (1, 1, 'problema preservado', 'Problema preservado', 'business_workflow')"""
        )

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.conn.execute(
            "INSERT INTO conclusion(investigation_id, text, conclusion_type, status) "
            "VALUES (1, 'Hipótese de oportunidade', 'opportunity', 'draft')"
        )
        self.conn.execute(
            "INSERT INTO opportunity(investigation_id, conclusion_id, title) "
            "VALUES (1, 1, 'Oportunidade preservada')"
        )
        self.conn.execute(
            """INSERT INTO opportunity_cluster
               (opportunity_id, cluster_id, investigation_id, relation)
               VALUES (1, 1, 1, 'primary_problem')"""
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunity").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunity_cluster").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO opportunity(investigation_id, conclusion_id, title, status) "
                "VALUES (1, 1, 'Oportunidade inválida', 'validated')"
            )
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TestUpgradeV15ParaV19(BancoTemporario):
    def test_adiciona_avaliacao_competitiva_e_revisao_adversarial_sem_perder_oportunidade(self):
        for versao, comandos in enumerate(MIGRATIONS[:15], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('V15 preservado')")
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, claim_kind, status) "
            "VALUES (1, 'Problema', 'hypothesis', 'draft')"
        )
        self.conn.execute(
            """INSERT INTO problem_cluster
               (investigation_id, claim_id, cluster_key, label, context_scope)
               VALUES (1, 1, 'problema', 'Problema', 'business_workflow')"""
        )
        self.conn.execute(
            "INSERT INTO conclusion(investigation_id, text, conclusion_type, status) "
            "VALUES (1, 'Hipótese', 'opportunity', 'draft')"
        )
        self.conn.execute(
            "INSERT INTO opportunity(investigation_id, conclusion_id, title) "
            "VALUES (1, 1, 'Oportunidade preservada')"
        )
        self.conn.execute(
            """INSERT INTO opportunity_cluster
               (opportunity_id, cluster_id, investigation_id, relation)
               VALUES (1, 1, 1, 'primary_problem')"""
        )

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(schema_version(self.conn), len(MIGRATIONS))
        self.assertEqual(
            self.conn.execute("SELECT title FROM opportunity WHERE id=1").fetchone()[0],
            "Oportunidade preservada",
        )
        expected = {
            "opportunity_competitor_gap", "opportunity_gap_evidence",
            "opportunity_competitor_gap_event", "opportunity_adversarial_review",
            "opportunity_adversarial_event",
        }
        found = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        self.assertTrue(expected.issubset(found))
        self.assertIn("competitor_page", found)
        self.assertTrue({
            "opportunity_experiment", "opportunity_experiment_observation",
            "opportunity_experiment_observation_evidence", "opportunity_experiment_event",
        }.issubset(found))
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO opportunity_adversarial_review
                   (investigation_id, opportunity_id, review_status)
                   VALUES (1, 1, 'reviewed')"""
            )


class TestUpgradeV16ParaV19(BancoTemporario):
    def test_adiciona_paginas_competitivas_sem_alterar_investigacoes_existentes(self):
        for version, commands in enumerate(MIGRATIONS[:16], start=1):
            with transaction(self.conn):
                for command in commands:
                    self.conn.execute(command)
                self.conn.execute(f"PRAGMA user_version = {version}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Investigação v16 preservada')")
        self.assertEqual(schema_version(self.conn), 16)

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(
            self.conn.execute("SELECT name FROM investigation WHERE id=1").fetchone()[0],
            "Investigação v16 preservada",
        )
        objects = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'trg_competitor_page_%'"
        )}
        self.assertEqual(len(objects), 2)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TestUpgradeV17ParaV19(BancoTemporario):
    def test_cria_experimentos_e_observacoes_sem_alterar_oportunidades_existentes(self):
        for version, commands in enumerate(MIGRATIONS[:17], start=1):
            with transaction(self.conn):
                for command in commands:
                    self.conn.execute(command)
                self.conn.execute(f"PRAGMA user_version = {version}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Investigação v17 preservada')")
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, claim_kind, status) "
            "VALUES (1, 'Problema preservado', 'hypothesis', 'draft')"
        )
        self.conn.execute(
            """INSERT INTO problem_cluster
               (investigation_id, claim_id, cluster_key, label, context_scope)
               VALUES (1, 1, 'problema', 'Problema', 'business_workflow')"""
        )
        self.conn.execute(
            "INSERT INTO conclusion(investigation_id, text, conclusion_type, status) "
            "VALUES (1, 'Hipótese preservada', 'opportunity', 'draft')"
        )
        self.conn.execute(
            "INSERT INTO opportunity(investigation_id, conclusion_id, title) "
            "VALUES (1, 1, 'Oportunidade preservada')"
        )
        self.conn.execute(
            """INSERT INTO opportunity_cluster
               (opportunity_id, cluster_id, investigation_id, relation)
               VALUES (1, 1, 1, 'primary_problem')"""
        )

        self.assertEqual(schema_version(self.conn), 17)
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(
            self.conn.execute("SELECT title FROM opportunity WHERE id=1").fetchone()[0],
            "Oportunidade preservada",
        )
        found = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        self.assertTrue({
            "opportunity_experiment", "opportunity_experiment_observation",
            "opportunity_experiment_observation_evidence", "opportunity_experiment_event",
        }.issubset(found))
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

        self.conn.execute(
            """INSERT INTO opportunity_experiment
               (investigation_id, opportunity_id, title, hypothesis, audience, method,
                success_criteria, failure_criteria)
               VALUES (1, 1, 'Experimento', 'Hipótese', 'Público', 'Entrevista', 'Sucesso', 'Fracasso')"""
        )
        self.assertEqual(self.conn.execute(
            "SELECT status FROM opportunity_experiment WHERE id=1"
        ).fetchone()[0], "draft")

    def test_triggers_protegem_transicoes_plano_e_inicio_das_observacoes(self):
        for version, commands in enumerate(MIGRATIONS, start=1):
            with transaction(self.conn):
                for command in commands:
                    self.conn.execute(command)
                self.conn.execute(f"PRAGMA user_version = {version}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Investigação')")
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, claim_kind, status) "
            "VALUES (1, 'Problema', 'hypothesis', 'draft')"
        )
        self.conn.execute(
            """INSERT INTO problem_cluster
               (investigation_id, claim_id, cluster_key, label, context_scope)
               VALUES (1, 1, 'problema', 'Problema', 'business_workflow')"""
        )
        self.conn.execute(
            "INSERT INTO conclusion(investigation_id, text, conclusion_type, status) "
            "VALUES (1, 'Oportunidade', 'opportunity', 'draft')"
        )
        self.conn.execute(
            "INSERT INTO opportunity(investigation_id, conclusion_id, title) VALUES (1, 1, 'Oportunidade')"
        )
        self.conn.execute(
            """INSERT INTO opportunity_experiment
               (investigation_id, opportunity_id, title, hypothesis, audience, method,
                success_criteria, failure_criteria)
               VALUES (1, 1, 'Experimento', 'Hipótese', 'Público', 'Entrevistas', 'Critério sucesso', 'Critério fracasso')"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE opportunity_experiment SET status='running' WHERE id=1")
        self.conn.execute("UPDATE opportunity_experiment SET status='planned' WHERE id=1")
        self.conn.execute("UPDATE opportunity_experiment SET status='running' WHERE id=1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE opportunity_experiment SET hypothesis='Alterada' WHERE id=1")
        self.conn.execute(
            """INSERT INTO opportunity_experiment_observation
               (investigation_id, experiment_id, observation_type, summary)
               VALUES (1, 1, 'interview', 'Relato anonimizado')"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO opportunity_experiment_observation
                   (investigation_id, experiment_id, observation_type, summary)
                   VALUES (2, 1, 'interview', 'Vínculo cruzado')"""
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE opportunity_experiment SET status='draft' WHERE id=1")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_chaves_compostas_impedem_vinculos_entre_investigacoes(self):
        for version, commands in enumerate(MIGRATIONS, start=1):
            with transaction(self.conn):
                for command in commands:
                    self.conn.execute(command)
                self.conn.execute(f"PRAGMA user_version = {version}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('A')")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('B')")
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, claim_kind, status) "
            "VALUES (1, 'Problema A', 'hypothesis', 'draft')"
        )
        self.conn.execute(
            """INSERT INTO problem_cluster
               (investigation_id, claim_id, cluster_key, label, context_scope)
               VALUES (1, 1, 'problema-a', 'Problema A', 'business_workflow')"""
        )
        self.conn.execute(
            "INSERT INTO conclusion(investigation_id, text, conclusion_type, status) "
            "VALUES (1, 'Oportunidade A', 'opportunity', 'draft')"
        )
        self.conn.execute(
            "INSERT INTO opportunity(investigation_id, conclusion_id, title) VALUES (1, 1, 'Oportunidade A')"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """INSERT INTO opportunity_experiment
                   (investigation_id, opportunity_id, title, hypothesis, audience, method,
                    success_criteria, failure_criteria)
                   VALUES (2, 1, 'Experimento cruzado', 'H', 'A', 'M', 'S', 'F')"""
            )


class TestUpgradeV18ParaV19(BancoTemporario):
    def test_backfill_preserva_origem_desconhecida_e_reabre_evidencia_aceita(self):
        # Constrói deliberadamente um banco v18 com uma evidência aceita sem
        # qualquer snapshot histórico da fonte.
        for versao, comandos in enumerate(MIGRATIONS[:18], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.conn.execute("INSERT INTO investigation(name) VALUES ('Banco legado v18')")
        self.conn.execute(
            """INSERT INTO search_document(provider, external_id, kind, url, title, text)
               VALUES ('hn_algolia', 'legacy-v18', 'story', 'https://example.test/legacy',
                       'Fonte antiga', 'Conteúdo existente na migração')"""
        )
        self.conn.execute(
            """INSERT INTO evidence
               (investigation_id, document_id, excerpt, evidence_type, review_status, quote_hash)
               VALUES (1, 1, 'Trecho legado aceito', 'problem_report', 'accepted', 'legacy-quote')"""
        )
        self.conn.execute(
            "INSERT INTO claim(investigation_id, text, status) VALUES (1, 'Claim legado', 'supported')"
        )
        self.conn.execute(
            "INSERT INTO claim_evidence(claim_id, evidence_id, investigation_id, relation) "
            "VALUES (1, 1, 1, 'supports')"
        )
        self.conn.execute(
            "INSERT INTO conclusion(investigation_id, text, status) "
            "VALUES (1, 'Conclusão legada', 'accepted')"
        )
        self.conn.execute(
            "INSERT INTO conclusion_claim(conclusion_id, claim_id, investigation_id, relation) "
            "VALUES (1, 1, 1, 'supports')"
        )

        self.assertEqual(schema_version(self.conn), 18)
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        evidence = self.conn.execute(
            "SELECT * FROM evidence WHERE id=1"
        ).fetchone()
        document = self.conn.execute(
            "SELECT current_version_id FROM search_document WHERE id=1"
        ).fetchone()
        self.assertEqual(evidence["review_status"], "needs_review")
        self.assertIsNone(evidence["origin_version_id"])
        self.assertIsNone(evidence["reviewed_version_id"])
        self.assertIsNotNone(document["current_version_id"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM search_document_version WHERE document_id=1").fetchone()[0],
            1,
        )
        version_status = self.conn.execute(
            "SELECT source_version_status, review_version_status "
            "FROM evidence_source_version_status WHERE evidence_id=1"
        ).fetchone()
        self.assertEqual(tuple(version_status), ("unknown", "unreviewed"))
        self.assertEqual(self.conn.execute("SELECT status FROM claim WHERE id=1").fetchone()[0], "needs_review")
        self.assertEqual(self.conn.execute("SELECT status FROM conclusion WHERE id=1").fetchone()[0], "needs_review")
        history = self.conn.execute(
            "SELECT previous_status, new_status, reason, reviewer, source_version_id "
            "FROM evidence_review_event WHERE evidence_id=1 ORDER BY id"
        ).fetchall()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["previous_status"], "accepted")
        self.assertEqual(history[0]["new_status"], "needs_review")
        self.assertEqual(history[0]["reviewer"], "system:source_version")
        self.assertIn("não foi preservada", history[0]["reason"])
        self.assertEqual(history[0]["source_version_id"], document["current_version_id"])
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

        # A rotina idempotente não duplica snapshots nem o evento da migração.
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM search_document_version").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM evidence_review_event WHERE evidence_id=1").fetchone()[0], 1)

        # A origem continua desconhecida, mas o usuário pode revisar a versão
        # atual do snapshot de base sem inventar que ela originou a evidência.
        from intel.knowledge_store import atualizar_revisao_evidencia
        atualizar_revisao_evidencia(
            self.conn, 1, "accepted", confirm_current_source=True,
            reason="Fonte atual conferida", reviewer="migration-test",
        )
        revalidated = self.conn.execute(
            "SELECT review_status, origin_version_id, reviewed_version_id FROM evidence WHERE id=1"
        ).fetchone()
        self.assertEqual(revalidated["review_status"], "accepted")
        self.assertIsNone(revalidated["origin_version_id"])
        self.assertEqual(revalidated["reviewed_version_id"], document["current_version_id"])
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))


if __name__ == "__main__":
    unittest.main()

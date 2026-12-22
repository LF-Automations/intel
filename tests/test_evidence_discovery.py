"""Testes da view evidence_document_discovery (migração v20).

A view deriva, dos vínculos já existentes, quais buscas/tarefas encontraram o
documento de uma evidência dentro da mesma investigação. Ela NÃO afirma que a
tarefa produziu o trecho, confirma uma hipótese ou viu uma versão específica.
"""

import json
import tempfile
import unittest
from pathlib import Path

from intel import analyzer, knowledge_store, search_store
from intel.db import connect, schema_version, transaction
from intel.hn_search import SearchHit, SearchResult
from intel.investigations import criar
from intel.manual_import import import_text_document
from intel.migrations import MIGRATIONS, migrate
from intel.orchestrator.store import claim_next_task, complete_task, create_run
from intel.planner.core import build_plan

VIEW = "evidence_document_discovery"
COLUNAS_DA_VIEW = [
    "evidence_id", "investigation_id", "document_id", "hit_id", "search_run_id",
    "provider", "query", "ran_at", "orchestration_task_id", "orch_run_id",
    "task_key", "facet_id", "payload_json",
]
TEXTO_COM_PROBLEMA = "O processo manual de faturamento consome muito tempo."


def _hit(external_id, *, title="Documento", text=TEXTO_COM_PROBLEMA):
    return SearchHit(
        external_id=external_id, kind="comment",
        url=f"https://news.ycombinator.com/item?id={external_id}",
        target_url=None, title=title, text=text, author="autor",
        published_at="2026-03-02T10:00:00Z", score=1,
    )


def _resultado(query, *hits):
    return SearchResult(
        provider="hn_algolia", query=query, params={}, total=len(hits), hits=tuple(hits),
    )


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.conn = connect(self.root / "intel.db")
        self.addCleanup(self.conn.close)

    # --- helpers que usam somente as APIs reais do projeto -----------------
    def criar_execucao(self, investigation_id):
        plan = build_plan(
            "cobrança para autônomos", investigation_id=investigation_id,
            sources=("hn_algolia",),
        )
        return create_run(self.conn, investigation_id, plan)

    def executar_tarefa(self, run_id, investigation_id, *hits):
        """Reivindica a próxima tarefa, persiste a busca vinculada a ela e conclui."""
        task = claim_next_task(self.conn, run_id)
        search_run_id = search_store.save_run(
            self.conn, _resultado(task["query"], *hits), investigation_id,
            orchestration_task_id=task["id"],
        )
        complete_task(self.conn, task["id"], {"search_run_id": search_run_id})
        return task, search_run_id

    def busca_sem_tarefa(self, investigation_id, query, *hits):
        return search_store.save_run(self.conn, _resultado(query, *hits), investigation_id)

    def documento(self, external_id):
        return self.conn.execute(
            "SELECT id FROM search_document WHERE provider='hn_algolia' AND external_id=?",
            (external_id,),
        ).fetchone()["id"]

    def evidencia(self, investigation_id, document_id, excerpt="Trecho de teste sobre faturamento."):
        return knowledge_store.criar_evidencia(
            self.conn, investigation_id=investigation_id, document_id=document_id,
            excerpt=excerpt, evidence_type="problem_report", review_status="needs_review",
        )

    def linhas(self, evidence_id):
        return self.conn.execute(
            f"SELECT * FROM {VIEW} WHERE evidence_id=? ORDER BY search_run_id, hit_id",
            (evidence_id,),
        ).fetchall()


class TestEstruturaDaView(Base):
    def setUp(self):
        super().setUp()
        migrate(self.conn)

    def test_migracao_20_cria_somente_a_view_com_as_colunas_documentadas(self):
        self.assertEqual(len(MIGRATIONS), 20)
        self.assertEqual(schema_version(self.conn), 20)
        tipo = self.conn.execute(
            "SELECT type FROM sqlite_master WHERE name=?", (VIEW,)
        ).fetchone()
        self.assertEqual(tipo["type"], "view")
        colunas = [row["name"] for row in self.conn.execute(f"PRAGMA table_info({VIEW})")]
        self.assertEqual(colunas, COLUNAS_DA_VIEW)
        # A migração v20 contém um único comando e é um CREATE VIEW.
        self.assertEqual(len(MIGRATIONS[19]), 1)
        self.assertTrue(MIGRATIONS[19][0].strip().upper().startswith("CREATE VIEW"))

    def test_schema_nao_guarda_versao_no_hit_nem_a_expoe_na_view(self):
        colunas_hit = {row["name"] for row in self.conn.execute("PRAGMA table_info(search_hit)")}
        self.assertFalse([c for c in colunas_hit if "version" in c])
        self.assertFalse([c for c in COLUNAS_DA_VIEW if "version" in c])


class TestDescobertaPorTarefa(Base):
    def setUp(self):
        super().setUp()
        migrate(self.conn)
        self.inv = criar(self.conn, "Investigação principal")
        self.run_id = self.criar_execucao(self.inv)

    def test_1_documento_encontrado_por_uma_tarefa(self):
        task, search_run_id = self.executar_tarefa(self.run_id, self.inv, _hit("d1"))
        evidence_id = self.evidencia(self.inv, self.documento("d1"))
        rows = self.linhas(evidence_id)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["investigation_id"], self.inv)
        self.assertEqual(row["document_id"], self.documento("d1"))
        self.assertEqual(row["search_run_id"], search_run_id)
        self.assertEqual(row["provider"], "hn_algolia")
        self.assertEqual(row["query"], task["query"])
        self.assertTrue(row["ran_at"])
        self.assertEqual(row["orchestration_task_id"], task["id"])
        self.assertEqual(row["orch_run_id"], self.run_id)
        self.assertEqual(row["task_key"], task["task_key"])
        self.assertEqual(row["facet_id"], task["facet_id"])
        self.assertIsInstance(json.loads(row["payload_json"]), dict)

    def test_2_documento_encontrado_por_duas_tarefas_gera_duas_linhas(self):
        task_a, run_a = self.executar_tarefa(self.run_id, self.inv, _hit("compartilhado"))
        task_b, run_b = self.executar_tarefa(self.run_id, self.inv, _hit("compartilhado"))
        self.assertNotEqual(task_a["id"], task_b["id"])
        evidence_id = self.evidencia(self.inv, self.documento("compartilhado"))
        rows = self.linhas(evidence_id)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["orchestration_task_id"] for r in rows}, {task_a["id"], task_b["id"]})
        self.assertEqual({r["search_run_id"] for r in rows}, {run_a, run_b})
        self.assertEqual(len({r["hit_id"] for r in rows}), 2)
        self.assertEqual({r["evidence_id"] for r in rows}, {evidence_id})

    def test_3_evidencia_sem_hit_na_investigacao_nao_gera_linhas(self):
        outra = criar(self.conn, "Outra investigação")
        self.busca_sem_tarefa(outra, "consulta de outra investigação", _hit("so-na-outra"))
        evidence_id = self.evidencia(self.inv, self.documento("so-na-outra"))
        self.assertEqual(self.linhas(evidence_id), [])
        self.assertEqual(
            self.conn.execute(f"SELECT count(*) FROM {VIEW} WHERE investigation_id=?", (self.inv,)).fetchone()[0],
            0,
        )

    def test_4_importacao_manual_aparece_sem_tarefa(self):
        arquivo = self.root / "pagina.txt"
        arquivo.write_text(
            "Alpha Cloud offers resource auditing. Manual setup is frustrating for customers.",
            encoding="utf-8",
        )
        resultado = import_text_document(
            self.conn, investigation_id=self.inv, title="Alpha Cloud",
            url="https://alpha.example/pricing", text_file=arquivo,
        )
        analyzer.analyze_investigation(self.conn, self.inv)
        evidencias = self.conn.execute(
            "SELECT id FROM evidence WHERE investigation_id=? AND document_id=?",
            (self.inv, resultado["document"]["id"]),
        ).fetchall()
        self.assertTrue(evidencias)
        for evidencia in evidencias:
            rows = self.linhas(evidencia["id"])
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["provider"], "manual_import")
            self.assertEqual(row["search_run_id"], resultado["run_id"])
            self.assertTrue(row["query"].startswith("manual import:"))
            for coluna in ("orchestration_task_id", "orch_run_id", "task_key", "facet_id", "payload_json"):
                self.assertIsNone(row[coluna], coluna)

    def test_5_reanalise_nao_cria_evidencias_nem_associacoes_persistidas(self):
        self.executar_tarefa(self.run_id, self.inv, _hit("reanalise"))
        primeira = analyzer.analyze_investigation(self.conn, self.inv)
        self.assertGreater(primeira["evidence_created"], 0)
        antes = {
            "evidence": self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0],
            "hit": self.conn.execute("SELECT count(*) FROM search_hit").fetchone()[0],
            "run": self.conn.execute("SELECT count(*) FROM search_run").fetchone()[0],
            "view": [tuple(r) for r in self.conn.execute(
                f"SELECT * FROM {VIEW} ORDER BY evidence_id, hit_id")],
        }
        self.assertTrue(antes["view"])
        # Toda evidência criada pelo Analyzer tem ao menos uma descoberta na view.
        for evidencia in self.conn.execute("SELECT id FROM evidence").fetchall():
            self.assertTrue(self.linhas(evidencia["id"]))
        segunda = analyzer.analyze_investigation(self.conn, self.inv)
        self.assertEqual(segunda["evidence_created"], 0)
        depois = {
            "evidence": self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0],
            "hit": self.conn.execute("SELECT count(*) FROM search_hit").fetchone()[0],
            "run": self.conn.execute("SELECT count(*) FROM search_run").fetchone()[0],
            "view": [tuple(r) for r in self.conn.execute(
                f"SELECT * FROM {VIEW} ORDER BY evidence_id, hit_id")],
        }
        self.assertEqual(antes, depois)

    def test_6_nova_versao_da_fonte_preserva_descoberta_e_adiciona_a_nova(self):
        task, run_antiga = self.executar_tarefa(
            self.run_id, self.inv, _hit("versionado", text="Texto original sobre conciliação manual."))
        document_id = self.documento("versionado")
        versao_original = self.conn.execute(
            "SELECT current_version_id FROM search_document WHERE id=?", (document_id,)
        ).fetchone()["current_version_id"]
        evidence_id = knowledge_store.criar_evidencia(
            self.conn, investigation_id=self.inv, document_id=document_id,
            excerpt="Texto original sobre conciliação manual.", evidence_type="problem_report",
            review_status="needs_review", source_version_id=versao_original,
        )
        antes = self.linhas(evidence_id)
        self.assertEqual(len(antes), 1)

        run_nova = self.busca_sem_tarefa(
            self.inv, "nova coleta",
            _hit("versionado", text="Texto atualizado: a equipe agora automatiza a conciliação."))
        versao_atual = self.conn.execute(
            "SELECT current_version_id FROM search_document WHERE id=?", (document_id,)
        ).fetchone()["current_version_id"]
        self.assertNotEqual(versao_atual, versao_original)

        depois = self.linhas(evidence_id)
        self.assertEqual(len(depois), 2)
        self.assertEqual({r["search_run_id"] for r in depois}, {run_antiga, run_nova})
        antiga = [r for r in depois if r["search_run_id"] == run_antiga][0]
        self.assertEqual(antiga["orchestration_task_id"], task["id"])
        nova = [r for r in depois if r["search_run_id"] == run_nova][0]
        self.assertIsNone(nova["orchestration_task_id"])
        # A origem da evidência continua a versão original; nenhuma linha afirma versão.
        evidencia = knowledge_store.obter_evidencia(self.conn, evidence_id)
        self.assertEqual(evidencia["origin_version_id"], versao_original)
        for row in depois:
            self.assertFalse([k for k in row.keys() if "version" in k])

    def test_8_excluir_tarefa_preserva_a_descoberta_com_tarefa_nula(self):
        task, search_run_id = self.executar_tarefa(self.run_id, self.inv, _hit("tarefa-removida"))
        evidence_id = self.evidencia(self.inv, self.documento("tarefa-removida"))
        self.assertEqual(self.linhas(evidence_id)[0]["orchestration_task_id"], task["id"])
        hits_antes = self.conn.execute("SELECT count(*) FROM search_hit").fetchone()[0]

        self.conn.execute("DELETE FROM orchestration_task WHERE id=?", (task["id"],))

        rows = self.linhas(evidence_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["search_run_id"], search_run_id)
        for coluna in ("orchestration_task_id", "orch_run_id", "task_key", "facet_id", "payload_json"):
            self.assertIsNone(rows[0][coluna], coluna)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_hit").fetchone()[0], hits_antes)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM search_run WHERE id=?", (search_run_id,)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_9_mesmo_documento_em_duas_investigacoes_nao_mistura_descobertas(self):
        outra = criar(self.conn, "Investigação B")
        outra_execucao = self.criar_execucao(outra)
        task_a, run_a = self.executar_tarefa(self.run_id, self.inv, _hit("global"))
        task_b, run_b = self.executar_tarefa(outra_execucao, outra, _hit("global"))
        manual_b = self.busca_sem_tarefa(outra, "busca manual B", _hit("global"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_document").fetchone()[0], 1)
        document_id = self.documento("global")
        evidencia_a = self.evidencia(self.inv, document_id)
        evidencia_b = self.evidencia(outra, document_id)
        self.assertNotEqual(evidencia_a, evidencia_b)

        rows_a = self.linhas(evidencia_a)
        rows_b = self.linhas(evidencia_b)
        self.assertEqual({r["search_run_id"] for r in rows_a}, {run_a})
        self.assertEqual({r["search_run_id"] for r in rows_b}, {run_b, manual_b})
        self.assertEqual({r["investigation_id"] for r in rows_a}, {self.inv})
        self.assertEqual({r["investigation_id"] for r in rows_b}, {outra})
        self.assertEqual({r["orchestration_task_id"] for r in rows_a}, {task_a["id"]})
        self.assertEqual({r["orchestration_task_id"] for r in rows_b}, {task_b["id"], None})

    def test_10_integridade_apos_uso_da_view(self):
        self.executar_tarefa(self.run_id, self.inv, _hit("integridade"))
        analyzer.analyze_investigation(self.conn, self.inv)
        self.conn.execute(f"SELECT * FROM {VIEW}").fetchall()
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")


class TestMigracaoV19ParaV20(Base):
    def _estado(self):
        """Objetos do schema e conteúdo de todas as tabelas, exceto a view nova."""
        objetos = {
            (row["type"], row["name"])
            for row in self.conn.execute("SELECT type, name FROM sqlite_master")
        }
        tabelas = [
            row["name"] for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        ]
        conteudo = {
            nome: sorted(repr(tuple(row)) for row in self.conn.execute(f'SELECT * FROM "{nome}"'))
            for nome in tabelas
        }
        return objetos, conteudo

    def test_7_banco_v19_com_dados_reais_chega_a_v20_sem_alterar_registros(self):
        # Mecanismo real: aplica exatamente as 19 primeiras migrações, como em test_db.py.
        for versao, comandos in enumerate(MIGRATIONS[:19], start=1):
            with transaction(self.conn):
                for comando in comandos:
                    self.conn.execute(comando)
                self.conn.execute(f"PRAGMA user_version = {versao}")
        self.assertEqual(schema_version(self.conn), 19)
        self.assertIsNone(self.conn.execute(
            f"SELECT 1 FROM sqlite_master WHERE name='{VIEW}'").fetchone())

        # Dados criados pelas APIs reais no schema v19.
        inv = criar(self.conn, "Banco legado v19")
        outra = criar(self.conn, "Outra investigação legada")
        run_id = self.criar_execucao(inv)
        task_a, run_a = self.executar_tarefa(run_id, inv, _hit("legado-1"))
        task_b, run_b = self.executar_tarefa(run_id, inv, _hit("legado-1"), _hit("legado-2"))
        manual = self.busca_sem_tarefa(inv, "busca antiga sem tarefa", _hit("legado-2"))
        self.busca_sem_tarefa(outra, "busca da outra", _hit("legado-3"))
        ev1 = self.evidencia(inv, self.documento("legado-1"), "Trecho legado 1.")
        ev2 = self.evidencia(inv, self.documento("legado-2"), "Trecho legado 2.")
        ev_sem_hit = self.evidencia(inv, self.documento("legado-3"), "Trecho sem hit na investigação.")

        objetos_antes, conteudo_antes = self._estado()

        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(schema_version(self.conn), 20)

        objetos_depois, conteudo_depois = self._estado()
        # Somente a view foi acrescentada: nenhuma tabela, índice ou trigger novos.
        self.assertEqual(objetos_depois - objetos_antes, {("view", VIEW)})
        self.assertEqual(objetos_antes - objetos_depois, set())
        # Nenhum registro de nenhuma tabela existente foi alterado, criado ou removido.
        self.assertEqual(conteudo_antes, conteudo_depois)

        # Evidências legadas passam a ter a descoberta derivada dos hits existentes.
        self.assertEqual({r["search_run_id"] for r in self.linhas(ev1)}, {run_a, run_b})
        self.assertEqual({r["orchestration_task_id"] for r in self.linhas(ev1)}, {task_a["id"], task_b["id"]})
        self.assertEqual({r["search_run_id"] for r in self.linhas(ev2)}, {run_b, manual})
        self.assertEqual({r["orchestration_task_id"] for r in self.linhas(ev2)}, {task_b["id"], None})
        # Nada é inventado para evidência sem hit na própria investigação.
        self.assertEqual(self.linhas(ev_sem_hit), [])

        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        # Idempotente.
        self.assertEqual(migrate(self.conn), len(MIGRATIONS))
        self.assertEqual(self._estado()[1], conteudo_depois)


if __name__ == "__main__":
    unittest.main()

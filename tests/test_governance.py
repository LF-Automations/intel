import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from intel import governance, providers
from intel.db import connect
from intel.governance import (MissingApiKey, ProviderCoolingDown,
                              ProviderNotAuthorized, QuotaExceeded)
from intel.migrations import migrate
from intel.providers import Limit, ProviderSpec, UnknownProvider

T0 = datetime(2026, 11, 9, 12, 0, 0, tzinfo=timezone.utc)
COM_CHAVE = {"TAVILY_API_KEY": "chave-de-teste"}


class BancoComSchema(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "teste.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)

    def eventos(self):
        return self.conn.execute("SELECT COUNT(*) FROM usage_event").fetchone()[0]


class TestMigracaoV2(BancoComSchema):
    def test_tabelas_criadas(self):
        tabelas = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue({"provider_consent", "usage_event"} <= tabelas)


class TestAutorizacao(BancoComSchema):
    def test_nada_vem_autorizado_por_padrao(self):
        self.assertEqual(governance.enabled_providers(self.conn), [])
        self.assertFalse(governance.is_enabled(self.conn, "hn_algolia"))

    def test_sem_autorizacao_nao_chama_e_nao_gasta_cota(self):
        with self.assertRaises(ProviderNotAuthorized):
            governance.authorize(self.conn, "hn_algolia", {"request": 1}, now=T0)
        self.assertEqual(self.eventos(), 0)

    def test_autorizar_e_revogar(self):
        governance.set_enabled(self.conn, "hn_algolia", True, now=T0)
        self.assertTrue(governance.is_enabled(self.conn, "hn_algolia"))
        governance.set_enabled(self.conn, "hn_algolia", False, now=T0)
        with self.assertRaises(ProviderNotAuthorized):
            governance.authorize(self.conn, "hn_algolia", {"request": 1}, now=T0)

    def test_autorizar_um_nao_autoriza_o_outro(self):
        governance.set_enabled(self.conn, "hn_algolia", True)
        self.assertEqual(governance.enabled_providers(self.conn, "search"), ["hn_algolia"])
        with self.assertRaises(ProviderNotAuthorized):
            governance.authorize(self.conn, "tavily", {"credit": 1}, environ=COM_CHAVE)

    def test_provedor_desconhecido(self):
        with self.assertRaises(UnknownProvider):
            governance.set_enabled(self.conn, "inexistente", True)
        with self.assertRaises(UnknownProvider):
            governance.authorize(self.conn, "inexistente", {"request": 1})

    def test_sem_chave_nao_chama(self):
        governance.set_enabled(self.conn, "tavily", True)
        for ambiente in ({}, {"TAVILY_API_KEY": "   "}):
            with self.assertRaises(MissingApiKey):
                governance.authorize(self.conn, "tavily", {"credit": 1}, environ=ambiente)
        self.assertEqual(self.eventos(), 0)

    def test_com_chave_registra_o_gasto(self):
        governance.set_enabled(self.conn, "tavily", True)
        governance.authorize(self.conn, "tavily", {"credit": 2}, environ=COM_CHAVE,
                             note="busca avançada", now=T0)
        self.assertEqual(governance.used(self.conn, "tavily", "credit", "month", T0), 2)


class TestCotaRigida(BancoComSchema):
    def setUp(self):
        super().setUp()
        governance.set_enabled(self.conn, "hn_algolia", True)

    def test_registra_cada_chamada(self):
        for _ in range(3):
            governance.authorize(self.conn, "hn_algolia", {"request": 1}, now=T0)
        self.assertEqual(governance.used(self.conn, "hn_algolia", "request", "hour", T0), 3)

    def test_interrompe_quando_a_cota_acaba(self):
        maximo = providers.get_spec("hn_algolia").limits[0].maximum  # por hora
        governance.authorize(self.conn, "hn_algolia", {"request": maximo}, now=T0)
        with self.assertRaises(QuotaExceeded) as ctx:
            governance.authorize(self.conn, "hn_algolia", {"request": 1}, now=T0)
        self.assertIn("esgotada", str(ctx.exception))
        self.assertEqual(self.eventos(), 1)  # a chamada recusada não foi registrada

    def test_pedido_maior_que_o_limite_e_recusado(self):
        with self.assertRaises(QuotaExceeded):
            governance.authorize(self.conn, "hn_algolia", {"request": 10**6}, now=T0)
        self.assertEqual(self.eventos(), 0)

    def test_janela_movel_libera_cota_com_o_tempo(self):
        maximo = providers.get_spec("hn_algolia").limits[0].maximum
        governance.authorize(self.conn, "hn_algolia", {"request": maximo}, now=T0)
        mais_tarde = T0 + timedelta(seconds=3601)
        governance.authorize(self.conn, "hn_algolia", {"request": 1}, now=mais_tarde)
        self.assertEqual(governance.used(self.conn, "hn_algolia", "request", "hour", mais_tarde), 1)

    def test_o_limite_diario_tambem_vale(self):
        hora = providers.get_spec("hn_algolia").limits[0].maximum
        dia = providers.get_spec("hn_algolia").limits[1].maximum
        t = T0
        gasto = 0
        while gasto + hora <= dia:           # enche o dia em blocos, uma hora depois do outro
            governance.authorize(self.conn, "hn_algolia", {"request": hora}, now=t)
            gasto += hora
            t += timedelta(seconds=3601)
        sobra = dia - gasto
        if sobra:
            governance.authorize(self.conn, "hn_algolia", {"request": sobra}, now=t)
        with self.assertRaises(QuotaExceeded):
            governance.authorize(self.conn, "hn_algolia", {"request": 1}, now=t)

    def test_unidade_ou_custo_invalido(self):
        for custos in ({"token": 1}, {"request": 0}, {"request": -1}, {"request": 1.5}, {}):
            with self.assertRaises(ValueError):
                governance.authorize(self.conn, "hn_algolia", custos, now=T0)

    def test_resumo_de_uso(self):
        governance.authorize(self.conn, "hn_algolia", {"request": 4}, now=T0)
        resumo = governance.usage_summary(self.conn, "hn_algolia", now=T0)
        self.assertEqual([r["used"] for r in resumo], [4, 4])
        self.assertEqual({r["window"] for r in resumo}, {"hour", "day"})


class TestCooldownPersistente(BancoComSchema):
    def setUp(self):
        super().setUp()
        governance.set_enabled(self.conn, "github_issues", True, now=T0)

    def test_cooldown_bloqueia_chamada_sem_consumir_cota_e_expira(self):
        governance.defer_provider(self.conn, "github_issues", 120, "rate limit", now=T0)
        self.assertEqual(governance.cooldown_remaining(self.conn, "github_issues", T0), 120)
        with self.assertRaises(ProviderCoolingDown):
            governance.authorize(self.conn, "github_issues", {"request": 1}, now=T0)
        self.assertEqual(self.eventos(), 0)
        self.assertEqual(
            governance.cooldown_remaining(
                self.conn, "github_issues", T0 + timedelta(seconds=121)
            ),
            0,
        )
        governance.authorize(
            self.conn, "github_issues", {"request": 1},
            now=T0 + timedelta(seconds=121),
        )
        self.assertEqual(self.eventos(), 1)

    def test_nova_pausa_curta_nao_reduz_pausa_existente(self):
        governance.defer_provider(self.conn, "github_issues", 120, "pausa longa", now=T0)
        governance.defer_provider(
            self.conn, "github_issues", 30, "resposta posterior", now=T0 + timedelta(seconds=10)
        )
        self.assertEqual(governance.cooldown_remaining(self.conn, "github_issues", T0), 120)
        info = governance.cooldown_info(self.conn, "github_issues")
        self.assertEqual(info["reason"], "resposta posterior")

    def test_recusa_cooldown_invalido_ou_excessivo(self):
        for seconds in (0, -1, True, 1.5, 8 * 86400):
            with self.assertRaises(ValueError):
                governance.defer_provider(self.conn, "github_issues", seconds, "inválido", now=T0)


class TestTudoOuNada(BancoComSchema):
    def test_se_uma_unidade_estoura_nada_e_registrado(self):
        falso = ProviderSpec(
            name="falso_llm", kind="llm", label="Falso", data_sent="-",
            limits=(Limit("request", "day", 10), Limit("token", "day", 1000)),
            published_free_limits=(Limit("request", "day", 20),),
        )
        with mock.patch.dict(providers.REGISTRY, {"falso_llm": falso}):
            governance.set_enabled(self.conn, "falso_llm", True)
            with self.assertRaises(QuotaExceeded):
                governance.authorize(self.conn, "falso_llm",
                                     {"request": 1, "token": 5000}, now=T0)
            self.assertEqual(self.eventos(), 0)
            governance.authorize(self.conn, "falso_llm",
                                 {"request": 1, "token": 900}, now=T0)
            self.assertEqual(self.eventos(), 2)


if __name__ == "__main__":
    unittest.main()

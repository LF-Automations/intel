import tempfile
import unittest
from pathlib import Path

from intel import investigations
from intel.db import connect
from intel.investigations import InvestigationError, NOME_MAX
from intel.migrations import migrate


class BancoComSchema(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "teste.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)


class TestCriar(BancoComSchema):
    def test_cria_e_persiste_com_descricao(self):
        novo_id = investigations.criar(self.conn, "  Fiscal QA  ", " foco em RTC ")
        inv = investigations.obter(self.conn, str(novo_id))
        self.assertEqual(inv["name"], "Fiscal QA")
        self.assertEqual(inv["description"], "foco em RTC")

    def test_ids_sao_sequenciais(self):
        a = investigations.criar(self.conn, "A")
        b = investigations.criar(self.conn, "B")
        self.assertEqual(b, a + 1)

    def test_nome_vazio_e_recusado(self):
        for nome in ("", "   "):
            with self.assertRaises(InvestigationError):
                investigations.criar(self.conn, nome)

    def test_nome_so_numeros_e_recusado(self):
        with self.assertRaises(InvestigationError):
            investigations.criar(self.conn, "2026")

    def test_nome_longo_demais_e_recusado(self):
        with self.assertRaises(InvestigationError):
            investigations.criar(self.conn, "x" * (NOME_MAX + 1))

    def test_duplicado_ignora_caixa(self):
        investigations.criar(self.conn, "Fiscal")
        with self.assertRaises(InvestigationError):
            investigations.criar(self.conn, "FISCAL")

    def test_duplicado_ignora_caixa_com_acentos(self):
        investigations.criar(self.conn, "Gestão de clínicas")
        with self.assertRaises(InvestigationError):
            investigations.criar(self.conn, "GESTÃO DE CLÍNICAS")

    def test_falha_nao_deixa_linha_pela_metade(self):
        investigations.criar(self.conn, "A")
        with self.assertRaises(InvestigationError):
            investigations.criar(self.conn, "a")
        self.assertEqual(len(investigations.listar(self.conn)), 1)


class TestConsulta(BancoComSchema):
    def test_obter_por_id_e_por_nome_sem_distinguir_caixa(self):
        novo_id = investigations.criar(self.conn, "Backup Restore")
        self.assertEqual(investigations.obter(self.conn, str(novo_id))["name"], "Backup Restore")
        self.assertEqual(investigations.obter(self.conn, "backup restore")["id"], novo_id)

    def test_obter_inexistente_retorna_none(self):
        self.assertIsNone(investigations.obter(self.conn, "99"))
        self.assertIsNone(investigations.obter(self.conn, "nada"))

    def test_listar_em_ordem_de_criacao(self):
        for nome in ("C", "A", "B"):
            investigations.criar(self.conn, nome)
        nomes = [i["name"] for i in investigations.listar(self.conn)]
        self.assertEqual(nomes, ["C", "A", "B"])


if __name__ == "__main__":
    unittest.main()

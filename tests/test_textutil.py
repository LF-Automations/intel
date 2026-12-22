import unittest

from intel.textutil import html_to_text, sanitize_terminal


class TestHtmlToText(unittest.TestCase):
    def test_vazio(self):
        self.assertEqual(html_to_text(""), "")
        self.assertEqual(html_to_text(None), "")

    def test_paragrafos_nao_fechados_como_no_hn(self):
        entrada = "We use sheets.<p>It is painful &#x27;really&#x27; &amp; slow"
        self.assertEqual(
            html_to_text(entrada),
            "We use sheets.\n\nIt is painful 'really' & slow",
        )

    def test_links_viram_o_texto(self):
        entrada = '<p>Veja <a href="https://x.com" rel="nofollow">https://x.com</a></p>'
        self.assertEqual(html_to_text(entrada), "Veja https://x.com")

    def test_scripts_e_estilos_sao_descartados(self):
        entrada = "<p>ok</p><script>roubar()</script><style>p{}</style>"
        self.assertEqual(html_to_text(entrada), "ok")

    def test_espacos_e_linhas_em_branco_sao_normalizados(self):
        entrada = "<p>a    b</p>\n\n\n<p>   c  </p>"
        self.assertEqual(html_to_text(entrada), "a b\n\nc")

    def test_br_vira_quebra_de_linha(self):
        self.assertEqual(html_to_text("a<br>b"), "a\nb")


class TestSanitizeTerminal(unittest.TestCase):
    def test_remove_ansi_e_controles_mantendo_unicode(self):
        valor = "\x1b[31mALERTA\x1b[0m\x00\x1b]0;janela\x07 ação"
        self.assertEqual(sanitize_terminal(valor), "ALERTA ação")



if __name__ == "__main__":
    unittest.main()

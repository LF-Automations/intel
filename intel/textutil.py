"""Utilidades de texto (somente biblioteca padrão)."""

from html.parser import HTMLParser
import re

_BLOCOS_GRANDES = {"p", "div", "pre", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCOS_PEQUENOS = {"br", "li", "tr"}
_IGNORAR = {"script", "style"}


class _Extrator(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes = []
        self._ignorando = 0

    def handle_starttag(self, tag, attrs):
        if tag in _IGNORAR:
            self._ignorando += 1
        elif tag in _BLOCOS_GRANDES:
            self.partes.append("\n\n")
        elif tag in _BLOCOS_PEQUENOS:
            self.partes.append("\n")

    def handle_endtag(self, tag):
        if tag in _IGNORAR:
            if self._ignorando:
                self._ignorando -= 1
        elif tag in _BLOCOS_GRANDES:
            self.partes.append("\n\n")

    def handle_data(self, data):
        if not self._ignorando:
            self.partes.append(data)


def html_to_text(html: str) -> str:
    """Converte HTML em texto simples: parágrafos viram linhas em branco,
    entidades são decodificadas e scripts/estilos são descartados."""
    if not html:
        return ""
    extrator = _Extrator()
    extrator.feed(html)
    extrator.close()
    linhas = [" ".join(linha.split()) for linha in "".join(extrator.partes).splitlines()]
    saida = []
    for linha in linhas:
        if linha == "" and (not saida or saida[-1] == ""):
            continue
        saida.append(linha)
    return "\n".join(saida).strip()


_ANSI_ESCAPE = re.compile(
    r"\x1B(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1B\\)|[@-_])"
)


def sanitize_terminal(value: str) -> str:
    """Remove sequências ANSI e controles invisíveis antes de imprimir dados externos."""
    if not isinstance(value, str):
        return ""
    value = _ANSI_ESCAPE.sub("", value)
    return "".join(
        char for char in value
        if char in "\n\t" or (ord(char) >= 32 and not 0x7F <= ord(char) <= 0x9F)
    )

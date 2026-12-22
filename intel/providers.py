"""Catálogo de provedores externos permitidos e seus limites locais.

Este módulo NÃO faz rede. Cada provedor só pode ser usado com:
  1. autorização individual do usuário (tabela provider_consent);
  2. cota local rígida (tabela usage_event), conservadora e limitada por provedor;
  3. chave em variável de ambiente, quando exigida (nunca gravada em arquivo/banco).
O catálogo só registra integrações concebidas para uso sem cartão na modalidade gratuita.
As condições de cobrança da conta externa não são verificadas nem controladas pelo código.
"""

from dataclasses import dataclass

# Janelas móveis (em segundos). Móvel é mais conservador que "dia/mês de calendário"
# e dispensa saber o fuso/hora em que cada provedor zera a cota.
WINDOWS = {"hour": 3600, "day": 86400, "month": 30 * 86400}


class UnknownProvider(ValueError):
    """Nome de provedor que não existe no catálogo."""


@dataclass(frozen=True)
class Limit:
    unit: str      # "request", "credit", ...
    window: str    # "hour", "day" ou "month"
    maximum: int

    def __post_init__(self):
        if self.window not in WINDOWS:
            raise ValueError(f"janela inválida: {self.window}")
        if self.maximum <= 0:
            raise ValueError("o limite precisa ser positivo")


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    kind: str                         # "search" ou "llm"
    label: str
    data_sent: str                    # o que sai do computador, em linguagem simples
    limits: tuple                     # limites LOCAIS rígidos (tuple de Limit)
    published_free_limits: tuple      # tetos gratuitos publicados; vazio quando variáveis/não comparáveis
    key_env: str | None = None        # variável de ambiente da chave, se exigir
    requires_card: bool = False       # deve ser sempre False (há teste que garante)
    terms_url: str = ""
    verified_on: str = ""
    notes: str = ""

    @property
    def units(self) -> frozenset:
        return frozenset(limit.unit for limit in self.limits)


HN_ALGOLIA = ProviderSpec(
    name="hn_algolia",
    kind="search",
    label="Hacker News (Algolia)",
    data_sent=(
        "O texto da consulta, os filtros (tipo/período) e parâmetros de paginação "
        "são enviados à API pública do Hacker News (hn.algolia.com). Arquivos locais "
        "e o conteúdo do banco não são anexados automaticamente."
    ),
    limits=(Limit("request", "hour", 600), Limit("request", "day", 3000)),
    published_free_limits=(Limit("request", "hour", 10000),),
    terms_url="https://hn.algolia.com/api",
    verified_on="2026-11-09",
    notes="Gratuito, sem chave e sem cadastro. O limite local é bem menor que o teto de propósito.",
)

GITHUB_ISSUES = ProviderSpec(
    name="github_issues",
    kind="search",
    label="GitHub Issues públicas",
    data_sent=(
        "Os termos da consulta, filtros de tipo/data e paginação são enviados a "
        "api.github.com para pesquisar issues públicas. Não são enviados arquivos locais, "
        "código privado, tokens ou dados do banco."
    ),
    limits=(Limit("request", "hour", 6), Limit("request", "day", 24)),
    published_free_limits=(Limit("request", "hour", 60),),
    terms_url="https://docs.github.com/en/rest/search/searching-issues-and-pull-requests",
    verified_on="2026-11-14",
    notes=(
        "Sem chave e sem autenticação para issues públicas. A busca REST não autenticada "
        "tem limite publicado de 10 requisições por minuto e também está sujeita ao limite "
        "primário de 60 requisições por hora. O limite local é propositalmente muito menor."
    ),
)

STACKEXCHANGE = ProviderSpec(
    name="stackexchange",
    kind="search",
    label="Stack Exchange (perguntas públicas)",
    data_sent=(
        "Os termos da consulta, site selecionado, filtros de data e paginação são enviados "
        "a api.stackexchange.com. Apenas perguntas públicas dos sites escolhidos são lidas; "
        "nenhum conteúdo local é anexado."
    ),
    limits=(Limit("request", "hour", 20), Limit("request", "day", 80)),
    published_free_limits=(Limit("request", "day", 10000),),
    terms_url="https://api.stackexchange.com/docs",
    verified_on="2026-11-14",
    notes=(
        "Sem chave e sem autenticação obrigatória para pesquisa pública. A cota diária padrão "
        "sem token é compartilhada por IP; o provedor também pode exigir backoff por método. "
        "O limite local evita aproximar-se da cota publicada."
    ),
)

GROQ_LLM = ProviderSpec(
    name="groq_llm",
    kind="llm",
    label="GroqCloud (planejamento semântico)",
    data_sent=(
        "O tema digitado e metadados resumidos do plano determinístico (dimensões, "
        "nomes de clusters conhecidos e catálogo dos provedores selecionados) serão "
        "enviados à API Groq para propor segmentos, fluxos, problemas, perguntas e "
        "consultas. Documentos coletados, trechos de evidência, conteúdo do banco, "
        "arquivos locais e dados de clientes não são enviados. A Groq processa a "
        "requisição em nuvem conforme suas políticas de dados e registros temporários."
    ),
    limits=(Limit("request", "hour", 2), Limit("request", "day", 6)),
    published_free_limits=(),
    key_env="GROQ_API_KEY",
    terms_url="https://console.groq.com/docs/your-data",
    verified_on="2026-11-18",
    notes=(
        "A página oficial de limites lista atualmente openai/gpt-oss-20b no Free Plan "
        "(30 RPM, 1.000 RPD, 8K TPM e 200K TPD), mas informa que pode haver exceções e "
        "que os limites exatos dependem da organização; confira Settings > Limits. "
        "O upgrade do Free para Developer exige meio de pagamento e ativa cobrança por "
        "tokens. Para orçamento zero, permaneça no Free e não faça upgrade. Este programa "
        "não consegue consultar o plano de cobrança da conta nem bloquear cobranças se a "
        "conta já estiver no Developer; a cota local (2 chamadas/hora e 6/dia) não é um "
        "limite financeiro. Se a conta estiver em plano pago, não use este provedor. "
        "Requisições de inferência não são retidas por padrão segundo a documentação, "
        "mas podem existir registros temporários para confiabilidade e prevenção de abuso; "
        "não usar para temas confidenciais."
    ),
)


TAVILY = ProviderSpec(
    name="tavily",
    kind="search",
    label="Tavily (busca geral na web)",
    data_sent=(
        "O texto de cada consulta de busca é enviado à Tavily (api.tavily.com), "
        "que o processa nos servidores dela. Nenhum outro dado sai do computador."
    ),
    limits=(Limit("credit", "month", 900),),
    published_free_limits=(Limit("credit", "month", 1000),),
    key_env="TAVILY_API_KEY",
    terms_url="https://docs.tavily.com/guides/api-credits",
    verified_on="2026-11-16",
    notes=(
        "Plano gratuito de 1.000 créditos por mês, sem cartão (rever periodicamente). O limite local "
        "(900 em 30 dias móveis) deixa margem. Não cadastre pagamento na conta."
    ),
)

REGISTRY = {spec.name: spec for spec in (HN_ALGOLIA, GITHUB_ISSUES, STACKEXCHANGE, TAVILY, GROQ_LLM)}


def get_spec(name: str) -> ProviderSpec:
    try:
        return REGISTRY[name]
    except KeyError:
        validos = ", ".join(sorted(REGISTRY))
        raise UnknownProvider(f"Provedor desconhecido: '{name}'. Disponíveis: {validos}.") from None

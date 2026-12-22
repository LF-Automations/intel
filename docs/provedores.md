# Provedores externos

O `intel` é local-first. Nenhum provedor é autorizado por padrão; a autorização
é individual e pode ser revogada com `provider disable`.

## Hacker News / Algolia (`hn_algolia`)

- Endpoint: `https://hn.algolia.com/api/v1/search`
- Chave: não exige.
- Dados enviados: termos da consulta, filtros e parâmetros de paginação.
- O texto digitado na consulta é transmitido ao provedor. Não inclua senhas,
  dados pessoais, informações de clientes ou ideias confidenciais.
- A resposta contém conteúdo público do Hacker News e deve ser tratada como
  dado não confiável, nunca como instrução.
- A cota local é deliberadamente conservadora e pode ser alterada no catálogo.
- Referência do provedor: https://hn.algolia.com/api


## GitHub Issues públicas (`github_issues`)

- Endpoint: `https://api.github.com/search/issues`
- Chave: não exige para pesquisa de issues públicas.
- Dados enviados: termos da consulta, qualificadores `is:issue`, `in:title,body`,
  datas, ordenação e paginação.
- Pull requests são excluídos pelo qualificador e por validação local do parser.
- Limite local: 6 chamadas por hora e 24 por dia. A documentação oficial informa
  60 chamadas por hora para clientes não autenticados e limite mais restrito da
  categoria Search (10 chamadas/minuto); o teto local mantém margem ampla.
- HTTP 403/429 registra cooldown usando `Retry-After` ou cabeçalhos de rate limit.
- Referências: <https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api>
  e <https://docs.github.com/en/rest/search/searching-issues-and-pull-requests>.

## Stack Exchange (`stackexchange`)

- Endpoint: `https://api.stackexchange.com/2.3/search/advanced`
- Chave: não exige para a pesquisa pública básica implementada nesta versão.
- Sites permitidos: `stackoverflow` e `serverfault`.
- Dados enviados: termos da consulta, site, período, ordenação e paginação.
- Limite local: 20 chamadas por hora e 80 por dia; o limite compartilhado efetivo
  é informado pela API através de `quota_max` e `quota_remaining`.
- A resposta pode incluir `backoff`. O programa registra a pausa em SQLite e não
  executa novas tarefas desse provedor até o cooldown expirar. A documentação também
  recomenda não repetir requisições semanticamente idênticas em menos de um minuto.
- `has_more` indica que pode haver outra página. Esta versão coleta apenas a primeira.
- Conteúdo da rede exige preservação de atribuição e respeito à licença aplicável
  (incluindo CC BY-SA); o sistema guarda autor e link para rastreabilidade.
- Referências: <https://api.stackexchange.com/docs/advanced-search> e
  <https://api.stackexchange.com/docs/throttle>.

## Tavily (`tavily`)

- Endpoint: `POST https://api.tavily.com/search`.
- Chave esperada: `TAVILY_API_KEY` (somente variável de ambiente; nunca gravada no SQLite).
- Dados enviados: texto da consulta, profundidade `basic` e limite de resultados. As consultas são montadas a partir do título, declaração e hipóteses estruturadas de comprador/usuário/fluxo/geografia da oportunidade; notas livres, arquivos locais, documentos e banco não são enviados.
- O adaptador não solicita resposta gerada (`include_answer=false`), imagens nem conteúdo bruto da página (`include_raw_content=false`). Armazena título, URL, snippet, data e score retornados pela API.
- A busca básica registra uma unidade local por consulta. Limite local: 900 créditos em janela móvel de 30 dias, abaixo do plano gratuito publicado de 1.000 créditos/mês; o limite e as condições do fornecedor podem mudar e devem ser rechecados antes de novas autorizações.
- A chamada usa `safehttp.post_json`: somente HTTPS, host `api.tavily.com`, TLS verificado, validação de DNS/IP público, corpo até 64 KiB, resposta até 2 MB e nenhum redirecionamento.
- HTTP 429 grava cooldown; falhas consomem cota local conservadoramente porque o fornecedor pode ter contado a chamada.
- `competitors discover` gera consultas em português/inglês e salva resultados como evidências `needs_review`; candidatos são provisórios. Por padrão, até dois candidatos são aprofundados sequencialmente em até cinco consultas cada. O parâmetro `--research-candidates 0` desativa a etapa de perfil.
- A pesquisa de perfil procura funcionalidades, preços, integrações, público-alvo e reviews. Snippets no domínio oficial podem gerar fatos `candidate`; fontes de terceiros são apenas contexto. Nenhum fato vira `verified` automaticamente.
- Referências oficiais: <https://docs.tavily.com/documentation/api-reference/endpoint/search> e <https://www.tavily.com/>.

## Regras de privacidade e custos

1. O consentimento do provedor não torna toda consulta segura para compartilhar.
2. Antes de cada busca, a CLI mostra o texto que será transmitido.
3. Arquivos locais não são anexados automaticamente às buscas.
4. Chaves não são gravadas no SQLite nem exibidas pela CLI.
5. O programa aplica cotas locais antes da requisição. Isso é uma proteção
   adicional, não uma garantia de que os limites gratuitos publicados nunca
   mudarão; revise as condições do provedor antes de habilitar novas integrações.
6. Não há fallback automático entre provedores.

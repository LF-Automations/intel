# Fontes públicas adicionais — Fase 6.1

## Objetivo e escopo

A Fase 6.1 amplia a coleta automática, sem adicionar serviço pago nem dependência
Python externa. As integrações consultam conteúdo público via HTTPS, passam pelo
cliente `intel.safehttp`, usam o portão único de consentimento/cotas e persistem
os resultados no mesmo `search_store` usado pelo Hacker News.

Esta entrega inclui dois adaptadores:

- `github_issues`: issues públicas do GitHub REST API (`/search/issues`). Pull
  requests são excluídos tanto pelo qualificador `is:issue` quanto pelo parser.
- `stackexchange`: perguntas públicas via `/2.3/search/advanced`, somente nos
  sites `stackoverflow` e `serverfault` nesta versão.

Nenhum dos adaptadores exige chave ou conta para a consulta pública básica. O
usuário ainda precisa autorizar cada provedor individualmente. Não há troca
automática de provedor quando uma fonte falha.

## Limites locais e limites publicados

Os limites locais são intencionalmente conservadores e independentes por fonte:

| Provedor | Limite local | Referência do provedor |
|---|---:|---:|
| `github_issues` | 6 requisições/hora; 24/dia | A documentação informa limite primário de 60 requisições/hora sem autenticação e limite de busca próprio, de 10/minuto sem autenticação |
| `stackexchange` | 20 requisições/hora; 80/dia | A documentação descreve cota diária compartilhada e pode retornar `quota_max`, `quota_remaining` e `backoff` |

Os limites publicados podem mudar ou ser compartilhados com outros usuários do
mesmo IP. A API Stack Exchange informa a cota efetiva na resposta; o coletor
registra esses campos como diagnóstico. O teto local de 80/dia é aplicado mesmo
quando a resposta indica cota disponível maior. A documentação também recomenda
não repetir requisições semanticamente idênticas em menos de um minuto; a criação
idempotente de uma execução evita repetir a mesma tarefa já persistida. Não se deve
interpretar a cota publicada como garantia de disponibilidade.

Referências oficiais consultadas em 2026-11-14:

- GitHub REST API — rate limits: <https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api>
- GitHub REST API — search issues and pull requests: <https://docs.github.com/en/rest/search/searching-issues-and-pull-requests>
- Stack Exchange API — advanced search: <https://api.stackexchange.com/docs/advanced-search>
- Stack Exchange API — throttling/backoff: <https://api.stackexchange.com/docs/throttle>

## Governança e proteção

1. Nenhum provedor vem autorizado por padrão.
2. `provider enable` mostra os dados enviados e exige confirmação textual.
3. O custo local é registrado antes da chamada; uma falha de rede também pode consumir uma unidade.
4. HTTP 403/429 registra um cooldown persistente por provedor. GitHub usa `Retry-After` ou os cabeçalhos de rate limit quando disponíveis; caso contrário, aplica uma espera conservadora de 60 segundos. Stack Exchange respeita `Retry-After` e o campo `backoff` da resposta.
5. A CLI verifica cooldown antes de reivindicar tarefas. Nenhuma nova tarefa é iniciada enquanto a pausa persistir.
6. As conexões usam allowlist de host, HTTPS, bloqueio SSRF, limite de bytes e timeout via `safehttp`.
7. Consultas não devem conter senhas, informações pessoais, dados de clientes ou detalhes confidenciais. Somente os termos e filtros da consulta são enviados; o banco e arquivos locais não são anexados.

## Estratégia de consultas

O plano padrão inclui as três fontes implementadas:

```bash
python -m intel plan preview "AWS orphaned resources e desperdício em cloud"
```

A prévia padrão cria consultas `broad` e `deep`: Hacker News usa as facetas já
existentes, GitHub busca issues públicas (ordenadas por relevância e depois por
comentários) e Stack Exchange consulta Stack Overflow e Server Fault. O plano
não executa buscas.

Para selecionar fontes específicas:

```bash
python -m intel plan preview "AWS orphaned resources" \
  --sources github_issues,stackexchange

python -m intel orchestrator create --investigation 1 \
  --sources github_issues,stackexchange
```

Use os identificadores exatos: `hn_algolia`, `github_issues` e `stackexchange`.
A lista deve conter ao menos uma fonte implementada.

## Metadados e limitações dos resultados

Os resultados usam o mesmo formato interno (`SearchHit`/`SearchResult`) e as
mesmas tabelas `search_run`, `search_hit` e `search_document`. O identificador
externo é combinado com o nome do provedor para deduplicação. Cada resultado
mantém URL de origem, título, texto, autor, data e metadados da consulta.

GitHub retorna `total_count` e `incomplete_results`; este último é preservado.
Stack Exchange não fornece total global nesse endpoint: o sistema guarda a
quantidade retornada na página, registra `has_more` e marca `total_scope` como
`current_page`. Portanto, a métrica `api_total_hits` fica nula para Stack Exchange
em vez de fingir que o tamanho de uma página é o total de correspondências.

A coleta atual busca apenas a primeira página (`page=0`). Paginação automática,
coleta de comentários/issues de discussão, repositórios completos, perfis de
empresas, preços e páginas oficiais não fazem parte desta etapa.

## Limitações de representatividade

GitHub Issues representa problemas e solicitações reportados em projetos públicos.
Stack Overflow e Server Fault representam perguntas de comunidades técnicas.
Hacker News representa discussões de sua comunidade. Nenhuma dessas amostras é
representativa de compradores brasileiros, pequenas empresas ou clientes que
pagam por software. A ausência de relatos não prova ausência de problema.

Para avaliar demanda brasileira, combine os resultados técnicos com dados
públicos nacionais, pesquisas com compradores, entrevistas e validação comercial.
PNCP, IBGE, Dados.gov.br e Banco Central são fontes candidatas para etapas futuras;
não são coletores automáticos incluídos na Fase 6.1.

## Atribuição e reutilização

O sistema preserva URL e autor para permitir rastreabilidade. Conteúdo da Stack
Exchange está sujeito aos termos e à licença aplicáveis da rede (incluindo regras
de atribuição e compartilhamento sob CC BY-SA); relatórios que reproduzam trechos
ou conteúdo devem preservar autor e link da pergunta e cumprir a licença. O
conteúdo do GitHub pode estar sujeito a licenças distintas por repositório; a
consulta à API não concede licença geral para republicação. Para redistribuir
conteúdo, verifique a licença da origem.

## Avaliação que ainda falta

Testes automatizados usam respostas sintéticas e verificam parsing, deduplicação,
cotas, consentimento, backoff e persistência. Eles não provam a qualidade
semântica das descobertas em investigações reais. Antes de confiar em conclusões,
execute pilotos e revise amostras de falsos positivos, duplicatas entre fontes,
idioma, cobertura e contraevidências.


## Seleção de site Stack Exchange (Fase 6.1.1)

O planejador agora escolhe `pt.stackoverflow` para consultas curadas em português e mantém
Stack Overflow/Server Fault para consultas em inglês conforme o cluster. A seleção é
registrada em `source_options.site` no plano e na tarefa. Isso melhora o alinhamento de
idioma, mas não transforma o conjunto de perguntas em amostra representativa de empresas
brasileiras. A escolha do site continua sujeita à revisão da prévia antes da execução.

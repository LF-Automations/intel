# Planejador determinístico de pesquisas (plano v4.0)

## Objetivo e garantias

O planejador transforma um briefing em problemas pesquisáveis e consultas específicas
por provedor. É determinístico, local e não usa IA nem rede. `plan preview` não abre
as APIs, não consome cotas e não persiste tarefas.

Versão do plano: `4.0`. A versão faz parte do JSON e do hash; planos antigos permanecem
válidos e persistidos no histórico do orquestrador, mas uma nova prévia gera um novo hash.

## Comandos

Prévia para pequenas empresas:

```bash
python -m intel plan preview \
  "Problemas operacionais de pequenas empresas brasileiras" \
  --sources hn_algolia,github_issues,stackexchange
```

Prévia para uma hipótese específica:

```bash
python -m intel plan preview \
  "Cobrança e faturamento para prestadores de serviços" \
  --sources github_issues,stackexchange
```

Prévia com JSON:

```bash
python -m intel plan preview "AWS orphaned EBS volumes" \
  --sources github_issues,stackexchange --json
```

Benchmark estrutural offline:

```bash
python -m intel plan benchmark
python -m intel plan benchmark --json
```

`--limit` define resultados solicitados por consulta (padrão 20; máximo 50). Não reserva
cotas nem altera a quantidade de consultas planejadas.

## Decomposição por problemas

O planejador usa um catálogo determinístico e explícito. A correspondência ignora
maiúsculas, acentos e separadores/pontuação, mas não usa um modelo semântico nem faz
tradução livre.

Clusters atuais:

| Cluster | Escopo observado | Exemplos de expressões reconhecidas |
|---|---|---|
| `billing_finance` | Cobrança, faturamento, caixa e recebíveis | cobrança, notas fiscais, fluxo de caixa, invoice, payment reconciliation |
| `inventory_orders` | Estoque, inventário, pedidos e sincronização | controle de estoque, inventário, inventory, stock synchronization |
| `customer_channels` | Atendimento e canais digitais | WhatsApp, WhatsApp Business, suporte ao cliente, helpdesk |
| `manual_workflows` | Planilhas, digitação e trabalho repetitivo | processos manuais, retrabalho, automação de planilhas, manual data entry |
| `cloud_resource_hygiene` | Recursos de nuvem sem uso ou vínculo | orphaned EBS, unattached EBS, unused Elastic IP, cloud waste |

Um briefing amplo sobre pequenas empresas ativa quatro clusters de exploração: financeiro,
estoque/pedidos, atendimento/canais e processos manuais. Eles são hipóteses para pesquisa,
não afirmações de que toda pequena empresa enfrenta esses problemas.

Um briefing específico ativa apenas os clusters reconhecidos. Um briefing com mais de um
problema pode ativar múltiplos clusters. Pontuação e separadores são normalizados durante
a detecção: por exemplo, `Cobrança, faturamento e WhatsApp` pode acionar financeiro e
atendimento.

Temas não reconhecidos não são forçados a um cluster. O sistema conserva termos do briefing,
marca `unmapped_topic` e recomenda revisão humana. Não inventa tradução nem problema.

## Consultas específicas por fonte

Cada cluster tem consultas próprias para cada adaptador, com metadados sobre a finalidade
e a adequação daquela fonte. Não se envia o rótulo genérico do público-alvo como consulta
isolada.

- **GitHub Issues:** procura bugs, fricção de software e solicitações em issues públicas.
  Não inclui pull requests. A amostra depende de projetos que usam GitHub e publicam issues.
- **Stack Exchange:** procura perguntas técnicas. Para consultas em português usa o site
  `pt.stackoverflow`; para consultas em inglês usa Stack Overflow ou Server Fault,
  conforme o cluster. Perguntas técnicas não representam todos os compradores.
- **Hacker News:** busca discussões da comunidade tecnológica internacional; é um sinal
  qualitativo, não uma amostra de pequenas empresas brasileiras.

As consultas são independentes, curtas e limitadas pelo provedor. O planejador escolhe
idioma/site conforme o catálogo para temas conhecidos. Em temas não mapeados, aplica uma
heurística lexical simples ao texto original; o idioma inferido deve ser revisado.

## Etapas e orçamento

As tarefas recebem estágio `broad` ou `deep`:

- Briefing amplo de pequenas empresas: uma consulta ampla por cluster financeiro,
  estoque e atendimento, e uma consulta de aprofundamento para processos manuais.
- Problema específico: consulta inicial por cluster identificado e uma formulação de
  aprofundamento para o primeiro cluster.
- Tema não mapeado: uma busca lexical exploratória por provedor, em estágio amplo,
  acompanhada de alerta para revisão humana.

Orçamentos estruturais por plano: HN 30 tarefas, GitHub Issues 6 e Stack Exchange 6.
Esses orçamentos são limites internos de planejamento, não substituem as cotas do provedor
nem as cotas locais rígidas aplicadas na execução. Um plano pode caber no orçamento e ainda
assim ser recusado na execução por cota consumida, autorização ausente ou cooldown.

## Revisão de qualidade do plano

`quality_review` contém verificações explícitas:

1. decomposição reconhecida ou alerta de tema não mapeado;
2. cobertura dos clusters em cada fonte selecionada;
3. ausência de consultas que contenham apenas o público-alvo;
4. unicidade das consultas por provedor/site/termos normalizados;
5. orçamento interno por provedor;
6. alinhamento entre idioma da consulta e site Stack Exchange;
7. metadados de cluster, intenção e adequação da fonte;
8. limite de caracteres de cada API.

`ready` significa somente que as verificações estruturais passaram. `review` significa que
uma ou mais verificações exigem atenção. Nenhum dos estados afirma que os resultados serão
relevantes ou que existe oportunidade comercial.

## Benchmark offline

`intel.planner.quality_cases.json` contém nove casos de referência: perfil geral de pequenas
empresas em português e inglês, problemas específicos financeiros/estoque/atendimento/cloud,
problemas combinados e temas não mapeados em dois idiomas.

O comando `python -m intel plan benchmark` compara perfil, clusters esperados, cobertura por
fonte, duplicação, especificidade, orçamento, status de revisão, idioma/site, metadados e
limites de consulta. Ele não faz chamadas externas.

O benchmark é um teste de regressão das regras escritas pelos mantenedores. Não é uma
avaliação independente de relevância, não mede precisão dos resultados retornados pelas APIs,
não mede prevalência, tamanho de mercado nem disposição a pagar. Para isso é necessária
revisão humana de amostras reais, entrevistas e experimentos comerciais.

## Persistência e compatibilidade

O JSON do plano inclui `plan_version`, `decomposition`, `problem_clusters`, `quality_review`,
`source_profiles`, consultas e `plan_hash` SHA-256. Cada tarefa persiste em `payload_json`
o cluster, a intenção, o papel da consulta, a adequação da fonte e as opções específicas.
Não há migração de banco nesta etapa. Execuções antigas mantêm o plano e as consultas
originais; não são reescritas automaticamente.

## Filtros temporais

- `--since` e `--until` são inclusivos e usam `YYYY-MM-DD`.
- `--date-mode strict` ou `priority` é persistido no plano.
- `--investigation` herda o período salvo; parâmetros informados diretamente prevalecem.
- Cada adaptador aplica a janela segundo a data disponível em sua API; datas ausentes podem
  ser descartadas no modo `strict`.

## Limitações e próximos passos

- O catálogo de aliases é incompleto e requer curadoria conforme novos setores forem testados.
- A decomposição é baseada em regras, não em entendimento semântico amplo.
- Consultas de GitHub e Stack Exchange são predominantemente técnicas; não comprovam dor
  de comprador nem representam pequenas empresas brasileiras.
- A coleta atual busca apenas a primeira página de cada tarefa.
- A versão ainda não tem um classificador estatístico/semântico calibrado para relevância;
  documentos coletados devem ser triados e revisados.
- Fontes nacionais como PNCP, Dados.gov.br, IBGE e BCB ainda precisam de adaptadores.
- A disposição a pagar e a gravidade econômica exigem pesquisa com compradores reais.


## Catálogo compartilhado com descoberta competitiva

Os clusters em `intel/planner/discovery.py` também expõem metadados
`market_search`: termos PT/EN, descrições de fluxo e grupos de âncoras de produto.
A descoberta competitiva da Fase 7.3 usa `decompose_brief()` para selecionar os
clusters pertinentes e reutiliza esses metadados para consultas e filtros de
candidatos. O fallback `unmapped_topic` preserva os termos originais sem inventar
uma categoria ou tradução. Atualizar o catálogo de clusters pode, portanto,
ampliar a cobertura do planejador e da descoberta competitiva; a aderência
lexical resultante continua sendo apenas uma sugestão revisável.

# Correção da estratégia de descoberta

## Mudança de abordagem

A versão 2 do planejador não concatena o briefing completo a cada consulta. O briefing
continua salvo integralmente no plano, mas a busca recebe âncoras curtas extraídas por
um dicionário curado de termos conhecidos e expressões alternativas. Quando o domínio
não é reconhecido, o sistema mantém os termos úteis originais em português e não inventa
uma tradução.

Consultas em português e inglês são requisições independentes. Elas não são colocadas
na mesma frase como se fossem operadores OR. Os termos de uma consulta continuam sujeitos
à semântica textual do provedor.

## Etapas

1. `broad`: busca expressões amplas e alternativas curtas no idioma reconhecido. Para
   pequenas empresas, por exemplo, gera `small business`, `small companies`,
   `pequenas empresas` e `pequeno negócio`.
2. `deep`: acrescenta uma faceta por consulta, como problemas, público, trabalho manual,
   planilhas, software, preços, reclamações, pedidos de funcionalidades, integração e
   contraevidências.

O comando `orchestrator execute RUN_ID` executa somente a primeira etapa ainda pendente.
`--max-tasks` reduz o tamanho do lote dentro dessa etapa. Depois de revisar a descoberta
ampla, uma nova chamada pode executar o aprofundamento.

## Diagnóstico por consulta

`search_run.params.metrics` registra:

- `api_total_hits`: total informado pela API;
- `raw_items_received`: itens da página recebidos;
- `valid_items` e `invalid_items`: itens normalizados e descartados;
- `duplicates_in_page`: IDs repetidos dentro da mesma página;
- `temporal_drops`: itens removidos pelo filtro local `strict`;
- `unique_documents_in_page`: documentos únicos nesta página;
- `already_known_documents`: documentos que já existiam no catálogo global antes da busca;
- `new_documents`: documentos inéditos adicionados ao catálogo;
- `valid_result_rate_pct`: válidos / itens recebidos;
- `page_fill_rate_pct`: documentos únicos / limite solicitado;
- `page_coverage_pct`: documentos únicos recebidos / total informado pela API;
- `new_document_rate_pct`: novos / documentos únicos nesta página.

As taxas descrevem a eficiência técnica de cada página e não medem prevalência,
representatividade, qualidade semântica ou demanda de mercado. Um `api_total_hits` igual
a zero é um resultado da consulta e da fonte, não evidência de inexistência do problema.

## Filtros temporais e rastreabilidade

O plano continua armazenando `since`, `until` e `date_mode`. Cada tarefa persiste a
consulta literal, estágio, idioma, faceta, provedor e filtros temporais no `payload_json`.
A API recebe o filtro `numericFilters` no modo `strict`, e o coletor aplica novamente a
verificação local. Os itens sem data ou fora da janela são contados em `temporal_drops`.

Os diagnósticos são anexados a `search_run.params` e ao `result_json` da tarefa. Não é
necessária nova migração: os campos JSON existentes suportam esses metadados e os dados
legados permanecem legíveis.

## Fontes: papel e limites

O adaptador Hacker News está marcado como internacional e qualitativo. Ele serve para
localizar discussões técnicas, linguagem e hipóteses. Não representa pequenas empresas
brasileiras e não deve ser usado como estimativa de frequência, tamanho de mercado ou
prevalência.

`intel/collector/registry.py` separa o provedor de busca do tipo de tarefa e do adaptador
concreto. Apenas adaptadores efetivamente implementados aparecem no registro; constar no
catálogo de provedores não habilita o uso. Uma futura fonte deverá implementar seu cliente,
registrar governança/cotas e declarar escopo, termos e limitações antes de ser adicionada.

Fontes futuras a avaliar incluem bases públicas brasileiras, dados setoriais, portais de
compras públicas, comunidades locais com API/termos compatíveis e páginas públicas de
produtos/preços. Não foi ativado fallback pago nem adicionado serviço obrigatório.

## Validação de pesquisa

A validação de engenharia usa respostas simuladas e garante comportamento, rastreabilidade,
limites, cota, consentimento e segurança. A validade de mercado exige uma execução real,
revisão humana da pertinência e diversidade das evidências, e comparação com fontes
independentes adequadas ao público investigado.

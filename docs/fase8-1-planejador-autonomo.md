# Fase 8.1 — Contrato do Planejador Autônomo de Pesquisa de Oportunidades Tecnológicas

## Objetivo

Receber um tema em linguagem natural e produzir um plano estruturado, rastreável e executável de pesquisa de mercado, com foco em problemas que possam ser resolvidos ou apoiados por software e tecnologia.

O planejador não deve exigir que o usuário já conheça segmentos, problemas, concorrentes, perguntas ou fontes. Deve separar hipóteses de descobertas e explicitar o que as fontes disponíveis não conseguem cobrir.

## Escopo desta entrega

Esta primeira entrega introduz o contrato `intel.market_research_plan` versão `1.0`, anexa-o ao plano já usado pelo orquestrador e amplia o fallback para temas sem perfil curado.

O planejador continua offline e determinístico. Não chama um LLM nem fontes externas durante `plan preview`. Para temas não reconhecidos, cria consultas em seis focos genéricos: problemas/impactos, processos/trabalho manual, soluções atuais, concorrentes/substitutos, integração/adoção e contraevidências. Os termos do tema original são preservados; o sistema não inventa tradução, setor ou segmento.

Essa camada é a primeira versão do contrato, não uma pesquisa comercial completa. O sistema ainda não identifica segmentos reais para temas genéricos sem enriquecimento semântico e não possui conectores para fontes comerciais necessárias.

## Contrato principal

Cada plano gerado contém `market_research_plan` com os campos:

- `schema`, `schema_version`, `objective`;
- `input`: tema, idioma detectado heuristicamente e geografia não inferida;
- `planning`: método, perfil, nível de interpretação, enriquecimento semântico e inferências proibidas;
- `market_discovery`: papéis a identificar, perguntas de segmentação e arquétipos de processos;
- `problem_hypotheses`: padrões genéricos sempre marcados como `unverified_hypothesis` e `not_a_finding=true`;
- `technology_fit_framework`: critérios para classificar problemas como solucionáveis por software, apoiados por software ou não primariamente tecnológicos;
- `research_dimensions`: dez dimensões canônicas, cada uma com pergunta, dados-alvo, famílias de fontes, IDs de consultas e estado de cobertura;
- `entity_discovery`: empresas, produtos, usuários, compradores, concorrentes e substitutos a identificar, com atributos a coletar;
- `source_strategy`: fontes conectadas e famílias necessárias ainda não conectadas;
- `adaptive_research_rules`: regras para aprofundar, procurar alternativas e contraevidências;
- `report_requirements`: estrutura mínima do futuro relatório;
- `execution_readiness`: quantidade de consultas, cobertura por dimensão e lacunas;
- `limitations`: limitações da etapa.

## Dimensões de pesquisa

1. `market_context` — contexto e estrutura do mercado.
2. `segments_and_buyers` — segmentos, usuários, compradores e decisores.
3. `workflows_and_processes` — processos e fluxos de trabalho.
4. `problems_and_impacts` — problemas, dores e impactos.
5. `technology_fit` — adequação a soluções de software.
6. `current_solutions` — soluções e alternativas atuais.
7. `competitors_and_substitutes` — empresas, concorrentes e substitutos.
8. `pricing_and_business_models` — preços e modelos comerciais.
9. `adoption_and_integration` — adoção, integração e barreiras.
10. `counterevidence_and_risks` — contraevidências, riscos e alternativas satisfatórias.

## Fontes e cobertura

Fontes com adaptador de execução no snapshot: Hacker News Algolia, GitHub Issues e Stack Exchange. São fontes técnicas/comunitárias e não representam uma amostra de compradores.

Famílias planejadas, mas sem coletor integrado ao planejador nesta etapa: sites oficiais de fornecedores, diretórios de software, avaliações de usuários, marketplaces, páginas de preço, relatórios setoriais, estatísticas públicas, vagas, cadastros empresariais, cases de clientes, associações, compras públicas e documentação oficial de fornecedores.

Uma dimensão só é marcada como coberta por sinal técnico parcial quando possui consultas ligadas a ela. Ausência de consulta/conector é explicitada; não deve ser apresentada como resultado negativo do mercado.

## Integração com o orquestrador

O objeto `market_research_plan` é incluído no hash do plano e persistido no JSON da execução. Cada tarefa executável recebe `dimension_id`, preservado no payload da tarefa. O banco continua no schema v18; esta fase não adiciona tabelas nem migrações.

O orquestrador valida o contrato e a dimensão de cada consulta antes de persistir a execução. Planos legados sem o campo `market_research_plan` continuam aceitos para compatibilidade, mas todos os novos planos do planejador incluem o contrato.

## Critérios de aceitação

- Um tema genérico produz um contrato válido com dez dimensões canônicas.
- Temas não reconhecidos não recebem segmentos reais, geografia, concorrentes ou problemas inventados.
- Hipóteses genéricas permanecem explicitamente não verificadas.
- O fallback cria consultas por seis focos, respeitando idioma, limites de API e cotas locais dos provedores.
- Cada consulta possui `dimension_id`, intenção, finalidade e adequação da fonte.
- A cobertura comercial insuficiente é declarada no plano.
- O mesmo input e as mesmas opções produzem o mesmo plano e hash.
- O orquestrador valida e persiste o contrato sem migração de banco.
- Benchmark offline cobre decomposições curadas e doze temas variados.

## Limitações conhecidas e próximas dependências

- `semantic_enrichment` permanece `not_used`; o contrato está preparado para receber um plano enriquecido, mas a geração semântica via modelo ainda não está implementada.
- A identificação real de segmentos para temas não reconhecidos depende de enriquecimento semântico e evidências de fontes.
- A coleta atual continua restrita a comunidades técnicas e issues de software.
- A Fase 8.2 deverá priorizar fontes comerciais, oficiais, avaliações, diretórios, marketplaces e dados setoriais.
- A Fase 8.4 deverá implementar o ciclo adaptativo de pesquisa e novas consultas com base nos resultados coletados.
- Relatórios e oportunidades só devem afirmar o que for sustentado por fontes; preço, tamanho de mercado, demanda e disposição a pagar permanecem desconhecidos quando não documentados.


## Complemento 8.1.1 — enriquecimento semântico opcional

A implementação inicial do contrato é determinística. O complemento opcional
`intel.planner.semantic` permite enriquecer o plano via Groq (`openai/gpt-oss-20b`)
com segmentos candidatos, fluxos, problemas, perguntas e consultas. Tudo permanece
marcado como hipótese não verificada. A chamada não coleta fontes de mercado; apenas
prepara o plano. Leia [`fase8-1-enriquecimento-semantico.md`](fase8-1-enriquecimento-semantico.md)
para dados enviados, consentimento, limites, uso, testes e limitações.

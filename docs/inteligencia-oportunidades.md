# Inteligência de oportunidades — desenho da Fase 7

> Documento de desenho histórico. Para os comandos atuais de análise adversarial e experimentos, consulte o [guia](guia.pt-BR.md).

Este documento descreve a camada de oportunidades construída sobre a base de
conhecimento existente. As subfases 7.1 (clusters de problemas) e 7.2 (registro
estruturado de hipóteses de oportunidade) estão implementadas no schema v15.
Análise adversarial, experimentos e relatórios permanecem para as subfases
seguintes.

## O que já existe e será reutilizado

| Necessidade | Recurso existente |
|---|---|
| Trecho auditável | `evidence` → `search_document` → `research_source` |
| Revisão humana | `evidence.review_status` e `evidence_review_event` |
| Alegação com suporte/contradição | `claim` e `claim_evidence` |
| Conclusão apoiada por alegações | `conclusion` e `conclusion_claim` |
| Concorrente e alternativa | `competitor` e `investigation_competitor` |
| Fato competitivo e fonte | `competitor_fact` e `competitor_fact_evidence` |
| Busca local de documentos | SQLite FTS5 |

O projeto já impede por código e triggers que evidências não aceitas sustentem
ou contradigam uma alegação. A Fase 7 deve continuar usando essa proteção, em
vez de criar relações paralelas menos seguras.

## Fluxo de trabalho

```text
Documentos coletados/importados
          |
          v
Evidências revisadas pelo usuário
          |
          +--> candidatas/needs_review: fila de triagem, não suporte
          |
          v
Evidências accepted
          |
          v
Clusters de problemas (claim canônica + metadados do cluster)
          |
          v
Hipóteses de oportunidade (conclusion + opportunity + clusters relacionados)
          |
          +--> concorrentes, substitutos e fatos competitivos
          +--> lacunas documentadas ou desconhecidas
          +--> contraevidências e explicações alternativas
          |
          v
Experimentos e validação humana
          |
          v
Relatório Markdown/JSON com cadeia de fontes
```

## Regras de contagem e independência

- Contar `search_document.id` distinto, não `search_hit`, busca, trecho ou
  reanálise.
- Apresentar separadamente número de documentos, hashes de conteúdo, domínios
  (`research_source`), autores conhecidos e contexto geográfico conhecido.
- Mesmo hash em documentos distintos é possível espelho/republicação; mostrar
  alerta e não somar como confirmação independente sem revisão.
- Um domínio distinto não garante uma fonte editorial independente. A métrica é
  cobertura observada, não independência estatística.
- Linguagem portuguesa, provedor Stack Exchange ou domínio `.br` isoladamente
  não prova que o autor é uma empresa brasileira ou comprador.
- `country_context` nulo permanece desconhecido.

## Modelo incremental

### 7.1 — `problem_cluster` (implementado)

O cluster terá uma `claim` canônica para expressar o problema, e metadados de
curadoria próprios: chave normalizada, rótulo, tema, escopo contextual,
hipótese de segmento, método de agrupamento e estado de revisão. A relação com
as evidências continuará em `claim_evidence`.

Isso separa duas perguntas:

- A alegação está sustentada, contradita ou ainda é insuficiente? (estado da
  `claim` e relações de evidência)
- Os documentos agrupados realmente descrevem o mesmo problema? (revisão do
  `problem_cluster`)

A versão implementada usa agrupamento manual. Não há sugestão automática nesta
subfase; isso evita unir problemas apenas por semelhança lexical superficial.
Nenhum cluster é aceito automaticamente nem prevalência é inferida.

### 7.2 — `opportunity` (implementada)

A migração v15 adiciona três estruturas:

- `opportunity`: registro de negócio ligado a uma `conclusion` do tipo
  `opportunity`. A conclusão guarda a síntese narrativa e suas claims em
  `conclusion_claim`; a oportunidade guarda título e hipóteses estruturadas.
- `opportunity_cluster`: liga uma oportunidade a um problema primário e a
  problemas relacionados/adjacentes. A claim de cada cluster é associada à
  conclusão por `conclusion_claim` com relação `qualifies`.
- `opportunity_event`: histórico de criação, atualização de campos, mudança de
  estado e associação de clusters, incluindo snapshots JSON do registro.

Campos disponíveis: comprador/pagador hipotético, usuário hipotético, fluxo
atual, alternativas e improvisos, hipótese de solução, proposta de valor,
monetização, geografia, premissas, perguntas em aberto, restrições e notas.
O problema e suas evidências são herdados dos clusters; não há uma segunda
cópia de evidências nem uma tabela paralela de fontes.

Estados disponíveis: `draft`, `needs_research`, `ready_for_validation`,
`rejected` e `archived`. Não há estado `validated` nesta subfase. O estado
`ready_for_validation` exige comprador, alternativas atuais, solução, proposta
de valor, premissas e perguntas em aberto. Ele significa apenas que existe uma
hipótese minimamente estruturada para desenhar experimentos na 7.4; não prova
que exista comprador, dor frequente ou disposição a pagar. A validação efetiva
continuará dependente dos experimentos e da revisão humana.

CLI disponível:

```bash
python -m intel opportunities create 1 CLUSTER_ID \
  --title "Título da oportunidade" \
  --statement "Hipótese de oportunidade a investigar."
python -m intel opportunities list 1
python -m intel opportunities show 1 OPPORTUNITY_ID
python -m intel opportunities update 1 OPPORTUNITY_ID \
  --buyer-hypothesis "Comprador hipotético" \
  --alternatives "Alternativas atuais" \
  --solution "Solução hipotética" \
  --value-proposition "Benefício esperado" \
  --assumptions "Premissas não comprovadas" \
  --questions "O que ainda precisa ser descoberto?"
python -m intel opportunities status 1 OPPORTUNITY_ID --status needs_research
python -m intel opportunities cluster add 1 OPPORTUNITY_ID CLUSTER_ID \
  --relation related_problem --rationale "Relação entre os problemas."
```

### 7.3 — concorrência e lacunas (implementada, schema v16; interpretação de páginas no v17)

A Fase 6 continua sendo a fonte de verdade para entidades, fatos e relações
competitivas. A Fase 7 referencia os IDs existentes. A migração v16 adiciona
avaliações competitivas por oportunidade/concorrente, evidências associadas e
histórico, sem copiar fatos nem criar outra cadeia de fontes.

A migração v17 adiciona `competitor_page` para interpretar páginas da descoberta
automática por oportunidade, empresa, tipo de página e fluxo provável. Isso não
altera as avaliações de lacunas existentes.

Tipos de avaliação:

- `documented_limitation`: limitação explícita registrada como fato `limitation`
  do concorrente e marcada `verified` com evidência de suporte `accepted`;
- `unmet_need`: necessidade delimitada do segmento, que só pode ser aceita se
  ao menos um cluster ligado à oportunidade tiver suporte `accepted`. A revisão
  não demonstra que todos os concorrentes ignoram a necessidade;
- `coverage_unknown`: a pesquisa disponível não permite concluir a cobertura.
  Seu único estado de conclusão é `reviewed_unknown`; nunca pode ser aceito
  como lacuna competitiva.

Para `documented_limitation` e `unmet_need`, a aceitação exige concorrente
confirmado, motivo explícito e os requisitos de evidência do tipo. Contraevidência
`accepted` é mantida e reabre uma avaliação aceita para `needs_review`. A perda
de uma evidência que sustentava o fato ou a necessidade também provoca revisão.

CLI disponível:

```bash
python -m intel opportunities gap add 1 OPPORTUNITY_ID COMPETITOR_ID \
  --type coverage_unknown --scope "integração X no plano de entrada" \
  --statement "A documentação disponível não esclarece este escopo."
python -m intel opportunities gap list 1 OPPORTUNITY_ID
python -m intel opportunities gap show 1 GAP_ID
python -m intel opportunities gap evidence add 1 GAP_ID EVIDENCE_ID \
  --relation contradicts --rationale "Fonte informa recurso que pode resolver a necessidade."
python -m intel opportunities gap review 1 GAP_ID --status reviewed_unknown \
  --reason "Documentação consultada não esclarece o escopo."
python -m intel opportunities adversarial set 1 OPPORTUNITY_ID \
  --alternative-explanations "A dor pode ser resolvida por ERP existente." \
  --counterevidence-sought "Buscar concorrentes e relatos de processos automatizados." \
  --risks "Baixo volume ou baixa frequência do problema." \
  --dependencies "Acesso a dados e integrações de terceiros." \
  --abandonment-conditions "Abandonar se as entrevistas não confirmarem impacto relevante."
python -m intel opportunities adversarial review 1 OPPORTUNITY_ID \
  --status reviewed --reason "Alternativas, riscos e critérios de abandono examinados."
python -m intel opportunities adversarial show 1 OPPORTUNITY_ID
```

`accepted` representa uma avaliação humana aceita apenas dentro do escopo
registrado, não valida a oportunidade nem demonstra ausência universal de
alternativas. Campo vazio na matriz continua significando `não documentado`.

### 7.4 — experimentos

Experimentos registram hipóteses que podem ser refutadas: público, método,
critério de sucesso, critério de fracasso, amostra pretendida, execução e
resultado. Evidências de entrevistas/testes serão registradas com anonimização e
minimização de dados pessoais. Uma intenção verbal não será tratada como venda;
pagamento, piloto utilizado e carta de intenção serão categorias distintas.

## Estados e validação

Na 7.2, os estados são `draft`, `needs_research`, `ready_for_validation`,
`rejected` e `archived`. Não existe `validated`: a 7.2 ainda não executa nem
avalia experimentos. `ready_for_validation` requer campos mínimos de comprador,
alternativas, solução, proposta de valor, premissas e perguntas em aberto; isso
mede completude do registro, não qualidade da oportunidade.

A eventual decisão `validated` só poderá entrar em uma subfase posterior, com
checklist explícito, experimentos executados e decisão humana documentada. O
sistema não usará quantidade bruta de resultados nem força lexical como
probabilidade de sucesso.

A primeira versão não terá score único. Mostrará dimensões separadas e
explicáveis e lacunas: qualidade/aceitação das evidências, aderência ao segmento,
diversidade de fontes, intensidade do problema, alternativas, diferença
competitiva, validação comercial e riscos.

## CLI disponível nas subfases 7.1, 7.2 e 7.3

Os comandos de problemas (`intel problems`) e oportunidades (`intel opportunities`
ou alias singular `intel opportunity`) estão disponíveis. As oportunidades
reutilizam as conclusões e claims existentes e preservam o vínculo com um ou
mais clusters e suas fontes originais.

`opportunities create` cria uma hipótese em `draft`, não uma oportunidade
validada. Atualizações são registradas em `opportunity_event` com snapshot dos
campos. O comando `show` exibe hipóteses, clusters, evidências herdadas e
histórico.

## Exemplo do que o relatório deve dizer

Formulação correta:

> Foram encontrados 4 documentos distintos com evidências aceitas sobre
> conciliação manual. Eles vieram de 3 domínios. O país dos autores não foi
> confirmado em 3 documentos. Há 1 relato contrário. O corpus sugere uma
> hipótese para investigação, mas não permite estimar prevalência nem
> disposição a pagar.

Formulação proibida:

> 4 clientes brasileiros têm o problema e existe uma oportunidade validada.

O relatório deve sempre separar observação, inferência, hipótese e informação
não disponível.

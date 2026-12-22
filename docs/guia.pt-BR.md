# intel: plataforma pessoal de inteligência de mercado

Ferramenta local (uso pessoal) para investigar mercados, acumular evidências
rastreáveis e avaliar oportunidades. Python + SQLite, sem dependências externas.

## Requisitos
- Python 3.12 e SQLite com FTS5 (ambiente de desenvolvimento: Linux Mint 22.1)

## Uso

Execute a partir da raiz do projeto. A demonstração usa um banco temporário. Os demais comandos abrem o banco selecionado e podem aplicar migrações. Faça um backup antes de usar uma base existente.

    python3.12 -m venv .venv
    source .venv/bin/activate
    bash examples/demo.sh
    python -m intel --version

## Testes
    python -m unittest discover -v

## Banco de dados
O banco central fica em `~/.local/share/intel/intel.db` (altere com a variável `INTEL_DB`).

    python -m intel db init    # cria o banco e aplica as migrações
    python -m intel db info    # caminho, versão do schema e tabelas

Migrações: lista numerada em `intel/migrations.py`; nunca edite uma já aplicada.
O conteúdo dos documentos já coletados tem índice FTS5 local, sem chamadas externas.

## Investigações
    python -m intel investigation add "nome" -d "descrição"   # alias: inv
    python -m intel investigation list
    python -m intel investigation show <id|nome>

Nomes são únicos (ignorando maiúsculas e acentos de caixa) e não podem ser só números.

## Provedores externos
Nenhum provedor é autorizado por padrão. Consulte `docs/provedores.md` para saber
quais dados são enviados e quais integrações já estão implementadas. O texto da
consulta é transmitido ao provedor escolhido; não inclua dados pessoais,
segredos, dados de clientes ou ideias confidenciais.

    python -m intel provider list              # autorização, chave e cota local
    python -m intel provider enable <nome>     # autoriza (pede confirmação)
    python -m intel provider disable <nome>

Chaves ficam só em variáveis de ambiente (ex.: TAVILY_API_KEY). Tavily possui
adaptador de busca geral na web e é usado na descoberta competitiva. A integração
faz buscas `basic`, em sequência, não solicita resposta gerada nem extração de
página e aplica limite local de 900 créditos em 30 dias móveis.

## Período de investigação

O período pode ser salvo na investigação e será herdado pelas buscas associadas:

    python -m intel investigation add "Mercado B2B" --since 2025-01-01 --until 2026-11-11
    python -m intel investigation show "Mercado B2B"
    python -m intel search hn "small business invoicing" --investigation "Mercado B2B"

Também é possível ajustar o período de uma investigação existente:

    python -m intel investigation period "Mercado B2B" --since 2025-01-01 --until 2026-11-11 --mode strict

Ou definir o filtro diretamente na busca:

    python -m intel search hn "invoice automation" --since 2025-01-01 --date-mode strict

Modos temporais:
- `strict`: envia o filtro à API e valida localmente; descarta datas ausentes ou
  fora do intervalo solicitado.
- `priority`: preserva resultados antigos e sem data para contexto histórico.
  Nesta versão ainda não existe relatório que separe automaticamente esse
  contexto das evidências recentes.

`--page` seleciona uma página adicional do resultado (começa em zero). Cada
página consome uma requisição da cota local. O limite atual por página continua
sendo 50 hits.

## Modelo de conhecimento (schema v6+)

A partir do schema v6, o projeto separa descoberta de interpretação:

- `research_source`: origem normalizada por host (ou provedor, quando não há URL).
- `search_document`: documento global, deduplicado por provedor + ID externo; guarda hash,
  data de publicação, possível data de atualização e última coleta.
- `search_hit`: ocorrência do documento em uma busca específica.
- `evidence`: trecho candidato a evidência, contextualizado por investigação.
- `claim` e `claim_evidence`: alegações e relações de suporte, contradição ou contexto.
- `conclusion` e `conclusion_claim`: conclusões rastreadas até alegações.
- A partir do schema v10: `competitor`, `competitor_alias`, `investigation_competitor`,
  `competitor_link_evidence`, `competitor_fact` e `competitor_fact_evidence` para
  manter comparações competitivas ligadas a evidências da mesma investigação.
- O schema v11 adiciona `provider_cooldown` para registrar pausas de rate limit e
  backoff por provedor.
- O schema v12 adiciona `evidence.content_kind`, histórico `evidence_review_event`
  e triggers que impedem evidências não aceitas de sustentar/contradizer alegações.
- O schema v13 adiciona `evidence.context_scope` e `classification_current` para
  separar implementação, fluxo empresarial, processo de projeto e classificações
  históricas não reproduzidas.
- O schema v14 adiciona clusters de problemas (`problem_cluster`) ligados a claims
  existentes e histórico de revisão do agrupamento; evidências continuam em
  `claim_evidence`.
- O schema v15 adiciona `opportunity`, ligada a uma conclusão do tipo `opportunity`,
  `opportunity_cluster` para problemas primários/relacionados/adjacentes e
  `opportunity_event` com snapshots de alterações.
- O schema v16 adiciona avaliações competitivas delimitadas (`opportunity_competitor_gap`),
  ligações a evidências, histórico e revisão adversarial (explicações alternativas,
  contraevidências, riscos, dependências e condições de abandono).
- O schema v17 adiciona `competitor_page`, interpretação de páginas da descoberta
  competitiva ligada à empresa, oportunidade, documento e evidência; separa a
  identidade candidata da página e distingue fluxos como AP e AR.
- O schema v18 adiciona experimentos ligados a oportunidades, observações tipadas,
  vínculos com evidências existentes e histórico por snapshots; triggers protegem
  transições, congelam o plano durante a execução e preservam estados terminais.

- O schema v19 registra versões das fontes e o vínculo com a revisão.
- O schema v20 relaciona a descoberta de documentos a buscas e tarefas.

A mesma fonte/documento pode aparecer em várias buscas e investigações sem duplicação.
A evidência é contextualizada por investigação; por isso, o mesmo documento pode originar
registros de evidência diferentes em investigações distintas. Chaves estrangeiras compostas
impedem relacionar evidências, alegações e conclusões de investigações diferentes.

Os registros começam como `candidate` ou `draft`. A persistência não certifica a veracidade
de uma alegação nem transforma uma classificação automática em fato. `classification_confidence`
é confiança da classificação, não probabilidade de a afirmação ser verdadeira.
Consulte `docs/modelo-conhecimento.md` para o dicionário de dados e exemplos de uso Python.

## Planejamento de pesquisa de mercado (Fases 2, 6.1, 6.1.1 e 8.1)

O planejador gera uma prévia determinística, offline e sem consumo de cotas. O plano v5.0
mantém as decomposições curadas existentes e inclui o contrato `intel.market_research_plan`
v1.0, com dez dimensões de pesquisa, papéis de mercado a identificar, padrões de problemas
marcados como hipóteses não verificadas, critérios de adequação tecnológica, estratégia de
fontes, regras de aprofundamento e requisitos do futuro relatório.

Para temas sem perfil curado, o fallback preserva os termos originais e cria consultas em seis
focos: problemas/impactos, processos/trabalho manual, soluções atuais, concorrentes/substitutos,
integração/adoção e contraevidências. Ele não inventa segmentos, geografia, tradução ou fatos.
As fontes executáveis continuam sendo Hacker News, GitHub Issues e Stack Exchange; são sinais
exploratórios de comunidades técnicas, não amostra de compradores. O próprio contrato registra
as dimensões e famílias de fontes comerciais ainda sem coletor.

Por padrão usa Hacker News, GitHub Issues e Stack Exchange; você pode limitar com `--sources`:

```bash
python -m intel plan preview \
  "Problemas operacionais de pequenas empresas brasileiras" \
  --since 2025-01-01 --until 2026-11-11 --date-mode strict
```

Também pode herdar o período de uma investigação existente:

```bash
python -m intel plan preview "cobrança para prestadores de serviços" \
  --investigation "Mercado B2B"
```

Acrescente `--json` para obter o plano completo e o contrato de pesquisa em JSON e `--limit 10` para definir o número
de resultados por consulta na futura execução. Consulte `docs/fase8-1-planejador-autonomo.md`
para o contrato e as limitações desta etapa.
A prévia não executa buscas nem persiste tarefas; `orchestrator create` persiste a execução.

Cada busca nova também salva sinais heurísticos de ruído (autores automatizados, títulos
repetidos, concentração de autor e sobreposição lexical) sem descartar documentos. Consulte
`docs/qualidade-descoberta.md`; esses diagnósticos não substituem revisão humana.

O benchmark local verifica casos de decomposição curada e temas genéricos. Ele não mede relevância real dos resultados nem demanda:

```bash
python -m intel plan benchmark
```


## Orquestrador de pesquisas e coletores (Fases 3, 4 e 6.1)

Crie uma execução com `python -m intel orchestrator create --investigation ID`. O
plano padrão inclui Hacker News, GitHub Issues e Stack Exchange; selecione fontes
com `--sources hn_algolia,github_issues,stackexchange` quando quiser reduzir o
escopo. As tarefas são persistidas no SQLite e podem ser consultadas com `status`
e `tasks`.

Autorize individualmente apenas as fontes que pretende usar:

```bash
python -m intel provider enable hn_algolia
python -m intel provider enable github_issues
python -m intel provider enable stackexchange
python -m intel orchestrator execute ID --max-tasks 3
```

Digite `EXECUTAR` depois de revisar as consultas exatas que serão transmitidas.
Cada tarefa consome uma chamada da cota local correspondente. O comando aplica
a cota por provedor, executa sequencialmente e respeita cooldowns persistentes
em caso de rate limit/backoff. Após um lote parcial, use `orchestrator resume ID`
e execute novamente. As buscas são salvas nas mesmas tabelas e podem ser
localizadas com `python -m intel search runs`.

A execução atual coleta apenas a primeira página de cada tarefa. GitHub Issues
não inclui pull requests; Stack Exchange consulta Stack Overflow e Server Fault.
Essas fontes representam projetos públicos e comunidades técnicas, não o mercado
geral nem compradores brasileiros. Consulte `docs/fontes-publicas-fase6-1.md`
para limites, cobertura, atribuição e limitações.

## Análise determinística e evidências candidatas (Fase 5)

Depois de coletar documentos associados a uma investigação, execute a análise local:

```bash
python -m intel analyze 1 --limit-documents 500
python -m intel evidence list --investigation 1
python -m intel evidence list --investigation 1 --type problem_report
python -m intel evidence show 1
python -m intel evidence review 1 --status accepted --confirm-current-source --reason "Fonte original conferida"
python -m intel evidence history 1
python -m intel analysis runs 1
```

O analisador v1.2.1 usa regras lexicais em português e inglês, sem IA e sem tráfego
de rede. Ele gera até três trechos candidatos por documento, preserva a sentença
que sustenta a regra e associa cabeçalhos Markdown como contexto. Separa o tipo
da evidência da natureza do documento (pergunta técnica, requisito, ideia ou
conteúdo promocional). Todos começam em `needs_review`; a força heurística não é
probabilidade de verdade nem medida de prevalência ou disposição de pagar.
A migração v9 registra execuções e metadados de análise; a v12 adiciona natureza
do conteúdo, histórico de revisão e integridade da cadeia. Somente evidências
`accepted` podem sustentar ou contradizer alegações; relações `context` podem
preservar material ainda não revisado. Consulte `docs/analisador.md` e
`docs/modelo-conhecimento.md`.

Se uma investigação ainda não tiver documentos coletados, o comando registra
uma análise vazia e informa isso explicitamente. Ausência de documentos ou de
correspondência lexical não demonstra ausência de problemas no mercado.


## Correção da descoberta (versão 2)

O planejador agora usa consultas curtas em etapas `broad` e `deep`, com variantes PT/EN
independentes e um dicionário curado de sinônimos. O orquestrador executa primeiro a etapa
ampla. As métricas de cada consulta distinguem totais da API, itens recebidos, inválidos,
duplicados, descartes temporais, documentos novos e já conhecidos. O Hacker News é tratado
como fonte qualitativa internacional, não como amostra do mercado brasileiro. Consulte
[`docs/estrategia-descoberta.md`](estrategia-descoberta.md).


## Inteligência competitiva e importação manual de fontes (Fase 6)

O núcleo competitivo permite cadastrar empresas, classificá-las por investigação,
vincular evidências, registrar funcionalidades/preços e montar uma matriz sem
transformar campos desconhecidos em respostas negativas. Consulte
[`docs/inteligencia-competitiva.md`](inteligencia-competitiva.md) para o
fluxo completo.

```bash
# Importa localmente texto UTF-8 já coletado de uma página pública.
# O programa NÃO visita a URL nem transmite o conteúdo.
python -m intel document add 1 \
  --title "Produto X — preços" \
  --url "https://exemplo.com/pricing" \
  --text-file ~/pesquisa/produto-x-precos.txt \
  --published-at 2026-11-10

# Cadastra uma empresa como candidata e associa evidências já revisadas.
python -m intel competitors add 1 "Produto X" \
  --domain "https://exemplo.com" --classification direct
python -m intel competitors evidence add 1 1 15 --relation supports
python -m intel competitors review 1 1 --status confirmed

# Registra um atributo, valida-o e compara empresas.
python -m intel competitors fact add 1 1 \
  --attribute pricing --value "Plano inicial" \
  --amount 99 --currency BRL --period monthly --evidence 16
python -m intel competitors fact review 1 1 --status verified
python -m intel competitors compare 1
```

O comando `competitors mentions` procura aliases em documentos já associados à
investigação, usando FTS5 local. Menções são pistas lexicais, não confirmação de
identidade. Nesta versão não há coleta automática de páginas oficiais, crawling,
monitoramento de preços ou reconhecimento automático de concorrentes. A Fase 6.1
adiciona coletores de GitHub Issues e Stack Exchange, além do Hacker News; páginas oficiais e fontes nacionais estruturadas continuam planejadas para etapas futuras.

## Fase 7 — Inteligência de oportunidades

As subfases 7.1 e 7.2 implementam a passagem de clusters de problemas para
registros estruturados de hipóteses de oportunidade; a 7.3 acrescenta avaliações
competitivas delimitadas, revisão adversarial e descoberta assistida; a 7.4 registra
experimentos, observações e seus vínculos com evidências existentes. Isso não valida
automaticamente demanda, comprador, receita ou tamanho de mercado.

```bash
# Triagem e clusters de problemas
python -m intel problems candidates 1
python -m intel problems cluster list 1
python -m intel problems cluster show 1 2

# Cria uma hipótese de oportunidade a partir de um cluster
python -m intel opportunities create 1 2 \
  --title "Conciliação de pagamentos XRPL" \
  --statement "Hipótese: simplificar a associação de pagamentos XRPL às faturas."

# Lista, detalha e atualiza hipóteses
python -m intel opportunities list 1
python -m intel opportunities show 1 1
python -m intel opportunities update 1 1 \
  --buyer-hypothesis "Empresas que recebem XRP e emitem faturas." \
  --alternatives "Conferência manual em explorador e planilha." \
  --solution "Ferramenta de associação de transações a faturas." \
  --value-proposition "Reduzir o tempo e os erros de conciliação." \
  --assumptions "Há volume suficiente para justificar uma ferramenta dedicada." \
  --questions "Qual o volume mensal? Quanto custa o processo atual?"
```

`ready_for_validation` só pode ser usado quando comprador, alternativas, solução,
proposta de valor, premissas e perguntas em aberto estiverem descritos. Esse estado
significa que a hipótese está estruturada para desenhar experimentos; não significa
que a demanda foi validada. Não existe estado `validated` nesta subfase.

Evidências continuam vinculadas às claims dos clusters por `claim_evidence`, e as
conclusões de oportunidade reutilizam `conclusion`/`conclusion_claim`. Consulte
[`docs/inteligencia-oportunidades.md`](inteligencia-oportunidades.md).

## Fase 7.3: lacunas competitivas e análise adversarial

```bash
python -m intel opportunities gap add 1 OPPORTUNITY_ID COMPETITOR_ID \
  --type coverage_unknown --scope "integração X no plano de entrada" \
  --statement "A documentação consultada não esclarece este escopo."
python -m intel opportunities gap list 1 OPPORTUNITY_ID
python -m intel opportunities gap show 1 GAP_ID
python -m intel opportunities gap review 1 GAP_ID --status reviewed_unknown \
  --reason "O material disponível não permite concluir."
python -m intel opportunities adversarial set 1 OPPORTUNITY_ID \
  --alternative-explanations "A dor pode ser resolvida pelo ERP existente." \
  --counterevidence-sought "Procurar soluções concorrentes e relatos contrários." \
  --risks "Baixa frequência da dor." --dependencies "Acesso a APIs." \
  --abandonment-conditions "Abandonar se o problema não for recorrente."
python -m intel opportunities adversarial review 1 OPPORTUNITY_ID \
  --status reviewed --reason "Checklist adversarial concluído."
```

`coverage_unknown` significa desconhecido, nunca ausência de funcionalidade.
`documented_limitation` exige fato de limitação verificado; `unmet_need` exige
suporte accepted num problema ligado à oportunidade. `reviewed` na análise
adversarial significa apenas checklist examinado.

## Fase 7.4: experimentos e observações

O schema v18 registra experimentos separados por oportunidade, observações durante
a execução e associações às evidências já cadastradas na mesma investigação. Nenhum
documento ou evidência é duplicado, e a associação não altera `review_status`.

```bash
# Crie um experimento estruturado em draft
python -m intel opportunities experiment add 1 2 \
  --title "Entrevistas com responsáveis financeiros" \
  --hypothesis "Pequenas empresas gastam tempo digitando dados de faturas." \
  --audience "Responsáveis financeiros de pequenas empresas." \
  --method "Entrevistas semiestruturadas sobre o fluxo atual." \
  --success-criteria "Pelo menos 4 de 8 relatam recorrência e impacto operacional." \
  --failure-criteria "A maioria já automatiza o fluxo ou não reconhece impacto." \
  --target-sample 8

# Planeje e inicie o experimento
python -m intel opportunities experiment status 1 1 --status planned
python -m intel opportunities experiment status 1 1 --status running

# Registre observações anonimizadas durante a execução
python -m intel opportunities experiment observation add 1 1 \
  --type interview --summary "Participante descreveu digitação recorrente de dados." \
  --interpretation "Relato qualitativo; não representa prevalência."

# Associe uma evidência já existente à observação
python -m intel opportunities experiment observation evidence add 1 1 OBSERVATION_ID EVIDENCE_ID \
  --relation supports --rationale "Trecho compatível com o relato observado."

# Consulte e conclua com avaliação humana
python -m intel opportunities experiment show 1 1
python -m intel opportunities experiment status 1 1 --status completed \
  --result mixed --result-summary "Relatos divergentes; hipótese permanece incerta."
```

Estados do experimento: `draft -> planned -> running -> completed`, com possibilidade
de cancelamento antes da conclusão. Hipótese, público, método e critérios ficam
congelados ao iniciar. `completed` exige resultado humano (`supports`, `contradicts`,
`mixed` ou `inconclusive`) e resumo; não significa oportunidade validada. Observações
só podem ser registradas e vinculadas enquanto o experimento está `running`.
Tipos de observação distinguem reclamação pública, entrevista, pesquisa, pedido de
demonstração, piloto, uso efetivo, carta de intenção, pagamento e teste interno.
Registre apenas dados necessários e anonimizados; a CLI avisa, mas não detecta
automaticamente informações pessoais no texto.


## Complemento da Fase 7.3: descoberta competitiva automática

- Adaptador Tavily implementado via POST JSON no cliente HTTP seguro; método POST exige HTTPS, host permitido, TLS/DNS público validado e zero redirecionamentos.
- Busca Tavily `basic` envia somente consultas geradas a partir dos campos públicos/hypotéticos selecionados da oportunidade; não envia arquivos, banco local, notas livres, nem solicita resposta gerada, imagens ou conteúdo bruto.
- Governança usa consentimento individual, variável `TAVILY_API_KEY` e cota local de 900 créditos/30 dias móveis; cada consulta `basic` registra uma unidade. Falhas também consomem a reserva local por segurança.
- `competitors discover` gera consultas em português/inglês, exibe prévia sem rede, busca sequencialmente, deduplica por domínio/URL, persiste snippets e cria concorrentes `candidate`. Por padrão pesquisa perfil de até 2 candidatos, com até 5 consultas por candidato; `--research-candidates 0` desativa esse aprofundamento.
- `competitors reprocess INVESTIGATION_ID OPPORTUNITY_ID` reinterpreta localmente resultados Tavily históricos já salvos para a oportunidade, sem novas chamadas ou consumo de créditos.
- A descoberta separa a empresa da página: título descritivo não vira nome/alias automaticamente; páginas registram tipo, identidade sugerida, rótulo de página e fluxo provável (AP, AR, captura documental ou conciliação) em `competitor_page`, sempre vinculadas a evidência da mesma fonte. A interpretação é lexical e provisória.
- Perfis de descoberta reutilizam o catálogo `intel/planner/discovery.py`: clusters curados fornecem termos PT/EN e âncoras específicas de fluxo/produto; temas sem cluster permanecem no fallback com termos originais, sem tradução ou categoria inventada.
- `competitors research` pode aprofundar manualmente um candidato: funcionalidades, preços, integrações, público-alvo e reviews. Fatos extraídos de snippets ficam `candidate`; só páginas do domínio oficial podem sugerir fatos estruturados. Páginas externas de review ficam como contexto.
- Nenhum concorrente é confirmado automaticamente; nenhum fato é `verified`; evidências ficam `needs_review`. Resultados são pistas e exigem abertura da fonte original e revisão humana.
- Descoberta é sequencial; erro interrompe o lote e preserva resultados já persistidos. Não há crawling de sites, extração integral, IA local, classificação definitiva nem fallback automático.
- Testes incluem POST seguro, rejeição de URLs locais/IPs não globais, consentimento/cota, deduplicação, criação de candidatos e revisão de perfil; execução de rede real depende da chave Tavily e consentimento explícito do usuário.

### Refinamento de precisão da descoberta (2026-11-16)

O primeiro teste real da Tavily revelou falsos positivos em artigos, diretórios e
ferramentas de automação genérica. A descoberta foi refinada para expandir termos
por categoria (XRPL/cripto, conciliação financeira e processamento/captura de
faturas com OCR/AP automation), exigir aderência temática em grupos de termos e
sinais de produto, e excluir páginas editoriais/diretórios da criação de candidatos.
Todos os resultados ainda podem ser preservados como evidências `needs_review`.
Candidatos aprovados pelo filtro recebem ranking lexical explicável; os candidatos
mais aderentes são aprofundados primeiro. O ranking não é probabilidade de
concorrência e não substitui revisão humana.


## Fase 8.1 — Planejador autônomo de oportunidades tecnológicas

O `planner` produz o contrato `intel.market_research_plan` v1.0, com dez dimensões
canônicas de pesquisa. O comando `plan preview` continua offline e determinístico;
para temas não reconhecidos pelo catálogo, ele mantém os termos originais e cria
consultas genéricas, sem inventar segmentos reais, geografia, compradores ou
problemas confirmados.

### Enriquecimento semântico opcional via Groq

O enriquecimento semântico usa uma chamada ao modelo `openai/gpt-oss-20b` na Groq
para propor uma interpretação do tema, segmentos candidatos, fluxos de trabalho,
problemas, perguntas e consultas. O conteúdo produzido é sempre classificado como
hipótese não verificada. O modelo não recebe documentos, evidências, banco de dados,
arquivos locais ou dados de clientes.

O provedor `groq_llm` é separado dos provedores de busca. Sua autorização não autoriza
Hacker News, GitHub ou Stack Exchange, e a chamada semântica não executa buscas de
mercado. Os limites locais são de 2 requisições por hora e 6 por dia; os limites
reais da Groq variam por modelo e organização, então a cota local não garante que o
serviço aceite a requisição. A documentação lista atualmente o modelo `openai/gpt-oss-20b`
no Free Plan, mas recomenda conferir os limites da organização em Settings > Limits
(https://console.groq.com/docs/rate-limits). O upgrade de Free para Developer exige
meio de pagamento e ativa cobrança por tokens (https://console.groq.com/docs/billing-faqs).
O programa não consegue verificar o plano da conta nem impedir cobranças se ela já
estiver no Developer. Para orçamento zero, permaneça no Free e não faça upgrade; a cota
local é operacional, não um limite financeiro. A chave é lida somente de `GROQ_API_KEY`
e nunca é gravada no banco.

```bash
# Leia a chave sem mostrá-la na tela nem colocá-la no histórico do shell
read -rsp "GROQ_API_KEY: " GROQ_API_KEY
printf '\n'
export GROQ_API_KEY

# Autorize o provedor após revisar os dados enviados e as condições exibidas
python -m intel provider enable groq_llm

# Gere e persista um plano enriquecido. O programa pedirá confirmação ENRIQUECER GRATUITO.
python -m intel orchestrator create \
  --investigation 1 \
  --brief "Gestão de clínicas veterinárias" \
  --semantic

# Inspecione as tarefas. Nenhuma pesquisa de mercado foi executada pelo --semantic.
python -m intel orchestrator tasks RUN_ID
```

A confirmação `ENRIQUECER GRATUITO` envia somente o tema e metadados resumidos do plano
(dimensões, clusters conhecidos e provedores selecionados). A requisição à Groq
consome uma unidade de cota local mesmo se falhar após o envio. O plano resultante
é validado localmente, recebe hash novo e é persistido pelo orquestrador. Consultas
semânticas só são anexadas quando existe capacidade restante no orçamento local de
cada fonte.

Antes de executar as tarefas, autorize separadamente cada fonte de busca necessária
e revise o texto exato das consultas. As fontes de busca atualmente conectadas
continuam restritas a comunidades técnicas e issue trackers; portanto, o plano
semântico não substitui fontes comerciais, sites oficiais, avaliações, diretórios,
marketplaces ou dados setoriais, que permanecem como necessidade da Fase 8.2.

Consulte [`docs/fase8-1-planejador-autonomo.md`](fase8-1-planejador-autonomo.md)
e [`docs/fase8-1-enriquecimento-semantico.md`](fase8-1-enriquecimento-semantico.md)
para o contrato, limites e critérios de uso.

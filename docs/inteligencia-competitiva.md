# Inteligência competitiva rastreável (Fase 6)

A Fase 6 organiza concorrentes, alternativas, observações de produto e preços
em cima da cadeia de evidências já existente. Não é um rastreador automático de
empresas nem um verificador de afirmações.

## Modelo

- `competitor`: entidade global, reutilizável entre investigações.
- `competitor_alias`: nomes alternativos. Um alias pode ser ambíguo; sem domínio,
  o programa recusa resolver automaticamente quando encontra mais de uma empresa.
- `investigation_competitor`: relação da empresa com uma investigação, com tipo
  (`direct`, `indirect`, `substitute`, `adjacent`, `current_alternative`), estado
  (`candidate`, `needs_review`, `confirmed`, `rejected`) e confiança heurística.
- `competitor_link_evidence`: evidências que apoiam, contradizem ou contextualizam
  a classificação da empresa.
- `competitor_fact`: observação imutável por registro: público-alvo, proposta de
  valor, funcionalidade, integração, modelo de preço, preço, posicionamento,
  distribuição, segurança, implantação, suporte ou limitação.
- `competitor_fact_evidence`: uma ou mais evidências de suporte, contradição ou
  contexto associadas a cada observação.
- `competitor_page`: interpretação provisória de uma página descoberta para uma
  oportunidade específica. Guarda o título/URL por referência a `search_document`,
  tipo da página, fluxo empresarial provável, identidade candidata e rótulo da
  página. Não é um produto confirmado nem uma segunda entidade de empresa.

A empresa é global, mas sua classificação e seus fatos são contextualizados por
investigação. Duas observações incompatíveis não são sobrescritas: ficam como
registros separados, com suas fontes e datas de publicação.

## Fluxo recomendado

### 1. Trazer fontes públicas para o corpus

A coleta automática disponível nesta versão é o Hacker News. Para páginas
públicas encontradas fora dele (site oficial, preço, documentação, integrações,
termos e páginas de suporte), salve uma cópia em texto UTF-8 e importe-a:

```bash
python -m intel document add 1 \
  --title "Produto X — preços" \
  --url "https://exemplo.com/pricing" \
  --text-file ~/pesquisa/produto-x-precos.txt \
  --published-at 2026-11-10
```

A importação é exclusivamente local: não visita a URL, não faz scraping, não
transmite o texto e não usa cota de API. O arquivo deve conter texto público que
o usuário coletou e tem autorização para armazenar. Limite: 256 KiB por arquivo.
A URL é registrada como origem; a data de publicação é informada pelo usuário e
não verificada automaticamente. O conteúdo alterado gera uma nova versão do
documento, preservando a captura anterior.

Depois, gere evidências candidatas:

```bash
python -m intel analyze 1
python -m intel evidence list --investigation 1
python -m intel evidence show 15
```

Revise o trecho e confira a página original antes de aceitá-lo:

```bash
python -m intel evidence review 15 --status accepted --confirm-current-source --reason "Fonte original conferida"
```

Os estados aceitos são `candidate`, `needs_review`, `accepted` e `rejected`.

### 2. Cadastrar a empresa como candidata

```bash
python -m intel competitors add 1 "Produto X" \
  --domain "https://exemplo.com" \
  --classification direct \
  --confidence 0.4 \
  --rationale "Atua no mesmo público e resolve o mesmo fluxo."
```

Tipos de relação:

- `direct`: mesma categoria e problema/público semelhante.
- `indirect`: concorre por orçamento ou resolve parte do problema.
- `substitute`: solução substituta, ainda que não seja software equivalente.
- `adjacent`: atua em uma etapa ou mercado vizinho.
- `current_alternative`: processo manual, planilha ou alternativa já usada.

O cadastro começa em `candidate`; a confiança é uma avaliação inicial, não
probabilidade estatística. Adicionar a mesma empresa por domínio normalizado é
idempotente. Sem domínio, o nome normalizado é usado; um alias ambíguo exige que
o usuário informe o domínio.

### 3. Vincular evidência e confirmar a classificação

```bash
python -m intel competitors evidence add 1 1 15 \
  --relation supports \
  --rationale "A página identifica o público e a categoria do produto."
python -m intel competitors review 1 1 --status confirmed
```

A confirmação só é aceita quando existe ao menos uma evidência de suporte no
estado `accepted`. Uma evidência que contradiz a classificação pode ser ligada
com `--relation contradicts`; não deve ser apagada para favorecer uma hipótese.

### 4. Registrar atributos e preços

```bash
python -m intel competitors fact add 1 1 \
  --attribute feature \
  --value "Exportação para CSV" \
  --evidence 15

python -m intel competitors fact add 1 1 \
  --attribute pricing \
  --value "Plano inicial informado na página pública" \
  --amount 99 --currency BRL --period monthly \
  --evidence 16
```

Cada fato começa como `candidate`, exige ao menos uma evidência da mesma
investigação e pode receber novas evidências de suporte, contradição ou contexto:

```bash
python -m intel competitors fact evidence add 1 2 17 --relation contradicts
python -m intel competitors fact review 1 2 --status verified
```

`verified` exige pelo menos uma evidência de suporte já aceita por revisão
humana. Preços são observações: registre separadamente cada plano, moeda,
período de cobrança e página/data. Não compare valores sem normalizar moeda,
frequência, unidade cobrada e data.

### 5. Comparar e localizar menções no corpus local

```bash
python -m intel competitors list 1
python -m intel competitors show 1 1
python -m intel competitors mentions 1 1 --limit 50
python -m intel competitors compare 1
python -m intel competitors compare 1 --format json
```

`mentions` procura aliases como frases em documentos já coletados/importados
nesta investigação. É uma busca lexical local: não cria evidências, não visita
sites, não confirma identidade e pode deixar passar menções com grafia diferente.

A matriz mostra fatos `candidate`, `needs_review` e `verified`, IDs das evidências de suporte e
`Não documentado` para campos sem observação. **Não documentado não significa
que a empresa não oferece o recurso.** Os campos contraditórios e observações
rejeitadas permanecem consultáveis no perfil, em vez de serem apagados.

## Limitações e fronteiras desta versão

- O único coletor de busca automatizado é Hacker News Algolia; o escopo é
  internacional e não representa o mercado brasileiro.
- A importação manual aceita texto que o usuário já obteve. Não navega, não
  extrai HTML, não verifica se a página é oficial e não confirma datas ou preços.
- `mentions` usa FTS5 local e aliases explícitos; não faz reconhecimento
  automático de entidades nem descobre empresas novas sem intervenção.
- Não há ranking de concorrentes, estimativa de participação de mercado,
  análise automática de sentimento, monitoramento contínuo ou cálculo de
  similaridade de funcionalidades.
- Confiança da classificação e do fato é metadado de revisão, não probabilidade
  de verdade, escala de qualidade estatística ou medida de demanda.
- A matriz só reflete o corpus e as observações vinculadas àquela investigação.
  Ausência de evidência não é evidência de ausência.

### Descoberta automática na web (complemento da Fase 7.3)

O Tavily é o primeiro adaptador geral de busca web. O plano é determinístico e
sem LLM: identifica os clusters aplicáveis com o decompositor do planejador e
usa o catálogo `intel/planner/discovery.py` para expandir termos, fluxos e âncoras
em português e inglês. A escolha da categoria considera título, declaração,
contexto de fluxo e clusters de problema ligados à oportunidade; hipóteses de
comprador/usuário são usadas apenas como contexto de consulta, não para classificar
o nicho. Executa pesquisas `basic` sequenciais;
salva os resultados no corpus comum; e sugere candidatos por domínio e sinais
lexicais de produto/serviço. Diretórios, fóruns, redes sociais e imprensa podem
contribuir com contexto, mas não viram automaticamente empresas concorrentes.

Prévia sem rede:

```bash
python -m intel competitors discover 1 1
```

Após configurar a chave e autorizar Tavily, execute a busca:

```bash
python -m intel competitors discover 1 1 --execute
```

A CLI pede que o usuário digite `EXECUTAR`. Por padrão, até dois candidatos
novos/identificados são aprofundados em consultas sequenciais de funcionalidades,
preços, integrações, público-alvo e reviews. Para desativar o aprofundamento:

```bash
python -m intel competitors discover 1 1 --research-candidates 0
```

Para pesquisar um candidato já cadastrado:

```bash
python -m intel competitors research 1 1 --execute
```

Para reinterpretar resultados Tavily que já estão no banco com as regras atuais,
sem fazer novas chamadas nem consumir créditos:

```bash
python -m intel competitors reprocess 1 1
```

Esse comando só usa buscas históricas marcadas para a oportunidade indicada,
reaproveita evidências Tavily já persistidas e não apaga/rejeita candidatos
anteriores que deixaram de passar pelo filtro novo. Ele cria/atualiza as
interpretações em `competitor_page` e preserva os estados de revisão existentes.

A prévia estima a quantidade máxima de chamadas; a descoberta usa até oito
consultas e o aprofundamento até cinco por candidato. O máximo de candidatos
aprofundados é cinco. Cada busca básica registra uma unidade de crédito; o
limite local é 900 em 30 dias móveis. A execução pode parar ao atingir cooldown,
limite local ou erro, preservando resultados já gravados.

Quando nenhum cluster curado corresponde ao tema, a descoberta mantém um
fallback genérico com os termos originais da oportunidade: não inventa categoria
nem tradução. A expansão dinâmica cobre os clusters existentes no catálogo do
planner; nichos não representados continuam exigindo revisão/expansão do catálogo.
As âncoras de relevância são derivadas do cluster selecionado e exigem também um
sinal específico de produto/fluxo, não apenas palavras genéricas como
`software` ou `automation`.

A descoberta não é identificação definitiva. A identidade candidata passa a ser
extraída de um segmento de marca no título quando ele é claramente distinto de
termos descritivos; caso contrário, usa o rótulo do domínio. Títulos descritivos
não são adicionados automaticamente como alias da empresa. O nome global já
registrado não é renomeado em uma redescoberta: divergências ficam visíveis como
identidade sugerida na página, para revisão humana.

Cada página que passa pelo filtro é registrada em `competitor_page`, ligada à
empresa, oportunidade, documento e evidência da mesma investigação. Páginas
repetidas do mesmo documento para a mesma oportunidade atualizam uma única
interpretação; as evidências individuais continuam no histórico normal. O tipo
da página (`product`, `feature`, `solution`, `pricing`, `documentation`, entre
outros) e o fluxo provável (`accounts_payable`, `accounts_receivable`,
`payment_reconciliation`, `document_capture`, etc.) são classificações lexicais
provisórias. Em particular, emissão/cobrança de faturas (AR) não é tratada como
equivalente a receber/processar faturas de fornecedores (AP).

O campo `page_label` é somente um rótulo derivado do título, não um nome de
produto confirmado. Produtos não são inventados quando a fonte não fornece um
nome explícito. Veja as interpretações em `competitors show`. Os candidatos
continuam `candidate`; snippets viram evidências `needs_review`; fatos sugeridos
ficam `candidate`. Abra a página original, confirme identidade e escopo, e revise
a evidência antes de aceitar/confirmar.
Apenas conteúdo no domínio oficial sugere fatos estruturados; reviews e páginas
externas são ligadas como contexto. Não há crawling integral nem scraping de
páginas dos sites nesta versão.


## Integração com oportunidades — Fase 7.3

A Fase 7.3 não cria um catálogo paralelo de concorrentes nem copia fatos.
Avaliações competitivas apontam para `investigation_competitor` e, quando
aplicável, `competitor_fact` verificado, preservando as fontes em
`competitor_fact_evidence` e `evidence`.

Os tipos `documented_limitation`, `unmet_need` e `coverage_unknown` têm
requisitos diferentes. Um fato de limitação deve ser explícito e verificado;
uma necessidade não atendida precisa de suporte accepted no problema associado;
e cobertura desconhecida registra somente que o material consultado não permite
concluir. Nenhuma matriz vazia prova ausência de funcionalidade.

Contraevidências permanecem vinculadas e podem reabrir a avaliação. Alterações
na revisão de evidências, nos fatos ou na confirmação do concorrente também
reabrem avaliações dependentes para revisão humana.

### Refinamento após a primeira execução real

A primeira execução real revelou falsos positivos de artigos, diretórios e
plataformas sem aderência à oportunidade. O filtro de candidatos agora combina
famílias de termos de cada problema (por exemplo, XRPL/XRP + pagamentos + faturas;
ou faturas + OCR/captura/extração/contas a pagar) com sinais de produto. Títulos
de listas, guias, comparações, reviews e caminhos editoriais não são promovidos a
concorrentes. Os documentos continuam salvos no corpus para revisão/contexto.

A CLI ordena os candidatos pela pontuação lexical interna explicável e aprofunda
primeiro os mais aderentes. A pontuação não é probabilidade, relevância comercial
nem confirmação de concorrência. A seleção foi corrigida para não depender da
ordem alfabética retornada por `competitors list`.

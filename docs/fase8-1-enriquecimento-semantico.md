# Fase 8.1.1 — Enriquecimento semântico opcional via Groq

## Objetivo

Reduzir a dependência do catálogo curado e permitir que um tema genérico seja
interpretado em segmentos candidatos, fluxos de trabalho, problemas hipotéticos,
perguntas e consultas mais específicas. O resultado amplia o plano existente;
não é pesquisa de mercado nem evidência.

## Fluxo

1. `build_plan()` cria o plano determinístico e o contrato `market_research_plan`.
2. O usuário escolhe `orchestrator create --semantic`.
3. A CLI verifica autorização e `GROQ_API_KEY`, apresenta os dados que sairão do
   computador e exige a confirmação literal `ENRIQUECER GRATUITO`, após alerta sobre
   o plano de cobrança da conta.
4. `intel.planner.semantic.enrich_plan()` reserva uma requisição na governança e
   envia uma chamada JSON Schema estrita à API Groq.
5. A resposta é validada localmente; campos extras, dimensões inválidas, consultas
   de provedores não selecionados ou sem capacidade e limites excedidos são recusados.
6. Hipóteses e perguntas são anexadas ao contrato; consultas válidas são anexadas
   ao plano e recebem `dimension_id`.
7. O hash é recalculado e o orquestrador persiste o plano e as tarefas.
8. As consultas de mercado só são executadas posteriormente por
   `orchestrator execute`, com consentimento/cotas independentes dos coletores.

## Dados enviados

A requisição inclui somente:

- tema/briefing fornecido para a investigação;
- idioma detectado heuristicamente;
- identificador de perfil curado, se houver;
- rótulos dos clusters conhecidos pelo decompositor;
- IDs/títulos/perguntas das dez dimensões do plano;
- descrições e limitações resumidas dos provedores de busca selecionados;
- capacidade restante de consultas por provedor.

Não inclui documentos, trechos de evidências, conteúdo integral do banco, arquivos,
notas privadas, credenciais de fontes ou dados de clientes. O endpoint utilizado é
`https://api.groq.com/openai/v1/chat/completions`, restrito pelo cliente HTTP seguro
a HTTPS, porta 443, host `api.groq.com`, sem redirecionamentos.

O tema e o metadado enviado ainda podem conter informação que o próprio usuário
escreveu. Não usar briefing confidencial ou dados pessoais. A política da Groq deve
ser revisada antes de habilitar o provedor; a documentação de privacidade indica
tratamento de inferência sem retenção por padrão, com possível registro temporário
para confiabilidade/abuso. Isso não equivale a uma garantia de zero logging.

## Provedor, chave e governança

- Provedor lógico: `groq_llm` (`kind=llm`), separado de `hn_algolia`, `github_issues`,
  `stackexchange` e `tavily` (`kind=search`).
- Modelo inicial: `openai/gpt-oss-20b`.
- Chave: variável de ambiente `GROQ_API_KEY`; nunca é gravada em SQLite ou arquivo.
- Cota local: 2 requisições por hora e 6 por dia, janelas móveis.
- A página oficial de limites lista atualmente `openai/gpt-oss-20b` no Free Plan com
  30 RPM, 1.000 RPD, 8K TPM e 200K TPD, mas é um resumo e a própria Groq avisa que
  podem existir exceções; os limites exatos aparecem em Settings > Limits:
  https://console.groq.com/docs/rate-limits
- O upgrade para Developer e a cobrança por tokens estão descritos em:
  https://console.groq.com/docs/billing-faqs
- O upgrade de Free para Developer exige meio de pagamento e ativa cobrança por tokens.
  Para orçamento zero, permaneça explicitamente no Free e não faça upgrade. O programa
  não consegue consultar o plano de cobrança da conta nem bloquear custos se ela já
  estiver no Developer; a cota local de 2 chamadas/hora e 6/dia é um limite operacional,
  não um limite financeiro. Se a conta estiver em plano pago, não use este provedor.
- Falha de rede/HTTP após autorização consome a reserva local. HTTP 429 também grava
  cooldown local a partir de `Retry-After` (fallback de 60 segundos); não há fallback pago.
- O projeto não configura meio de pagamento, faturamento nem upgrade automático.
- Autorização para `groq_llm` não autoriza nem executa provedores de busca.

## Uso

Leia a chave sem ecoar o valor e exporte-a somente no terminal atual:

```bash
read -rsp "GROQ_API_KEY: " GROQ_API_KEY
printf '\n'
export GROQ_API_KEY
```

Autorize o provedor (sem `--yes`, para revisar a informação apresentada):

```bash
python -m intel provider enable groq_llm
```

Crie um plano enriquecido:

```bash
python -m intel orchestrator create \
  --investigation 1 \
  --brief "Gestão de clínicas veterinárias" \
  --semantic
```

Digite `ENRIQUECER GRATUITO` somente após conferir que sua conta está no plano Free
e revisar o que será enviado. A chamada semântica não executa consultas nas fontes de
mercado. Inspecione as tarefas:

```bash
python -m intel orchestrator status RUN_ID
python -m intel orchestrator tasks RUN_ID
```

A execução de consultas exige autorização própria para cada fonte e confirmação do
texto enviado:

```bash
python -m intel provider enable hn_algolia
python -m intel orchestrator execute RUN_ID --max-tasks 1
```

O comando acima é ilustrativo: a fonte precisa estar incluída no plano e autorizada.

## Validação e limites

Os testes são offline e substituem o POST seguro por uma resposta simulada. Validam:

- autorização, ausência de chave e cancelamento antes da chamada;
- formato de JSON Schema estrito e estrutura permitida;
- limites de itens e texto, IDs de dimensões, idioma e tags;
- consulta somente a provedores com capacidade restante no orçamento do planner;
- falhas HTTP 429, cooldown e consumo conservador de cota;
- hipóteses explicitamente não verificadas e segmentos reais ainda vazios;
- recálculo do hash e aceitação do plano pelo `create_run`.

Não houve chamada real à Groq durante os testes. A resposta real, qualidade semântica,
consistência de segmentos e relevância das consultas ainda precisam de avaliação
controlada pelo usuário. O benchmark offline determinístico 21/21 não mede essa
qualidade.

## Limitações atuais

- O modelo produz hipóteses, não fatos. Empresas/produtos específicos não são
  automaticamente confirmados ou registrados como concorrentes.
- Só pode propor consultas aos provedores de busca incluídos no plano e com
  capacidade local restante. As cotas de GitHub Issues e Stack Exchange já são
  ocupadas por parte das consultas genéricas em alguns temas; nesses planos o modelo
  pode gerar consultas adicionais apenas para fontes com capacidade restante.
- As fontes conectadas continuam sendo comunidades técnicas/issue trackers. Isso
  não substitui sites oficiais, diretórios comerciais, avaliações, páginas de preços,
  dados setoriais, estatísticas públicas ou registros empresariais.
- O LLM não pesquisa a web por si só; ele planeja. A coleta e a análise factual
  continuam dependendo dos conectores e etapas seguintes.
- Não estima tamanho de mercado, prevalência, receita, demanda pagante ou disposição
  a pagar.

## Próximos trabalhos

A Fase 8.2 deverá diversificar os conectores de pesquisa para fontes comerciais e
oficiais. A Fase 8.4 deverá usar resultados coletados para gerar novas consultas e
aprofundar a pesquisa. Depois, o pipeline precisará identificar entidades, cruzar
fatos e contraevidências e gerar relatórios rastreáveis.

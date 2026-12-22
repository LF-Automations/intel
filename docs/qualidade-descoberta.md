# Qualidade da descoberta — Fase 6.1.1

## Problema que motivou a etapa

O primeiro piloto com GitHub Issues e Stack Exchange pesquisou `small business` nas duas
fontes. O GitHub devolveu 19 itens novos em uma página de 20, mas parte relevante era ruído
(entre eles, registros automatizados repetidos de vagas). Stack Exchange também trouxe
perguntas técnicas variadas, nem todas ligadas a uma dor de compra. Isso demonstrou que
conectores funcionais não garantem consultas úteis.

A correção separa o público-alvo do problema: em vez de repetir `small business`, o plano
para pequenas empresas gera consultas sobre financeiro/cobrança, estoque/pedidos,
atendimento/canais e processos manuais.

## Decisões de desenho

- Decomposição determinística por catálogo de clusters e aliases revisáveis.
- Normalização de caixa, acentos e pontuação na detecção de aliases.
- Consultas específicas por provedor, com `problem_cluster_id`, `intent`, `query_role`,
  `source_fit` e `source_options`.
- Consultas em português no Stack Overflow em português (`pt.stackoverflow`) quando o
  catálogo seleciona expressões portuguesas; temas não mapeados preservam o idioma e o
  texto original, com inferência lexical explicitamente limitada.
- Temas desconhecidos permanecem `unmapped_topic` e recebem `quality_review.status=review`.
- Metadados estruturais e limites de cada API são verificados antes de persistir o plano.
- Cada busca nova recebe diagnósticos não destrutivos de autores com padrões de bot,
  títulos repetidos (normalizados), concentração de autor, ausência de conteúdo e
  sobreposição lexical entre consulta e resultados.
- Os diagnósticos ficam em `search_run.params.result_quality` e são exibidos por
  `search show` e `orchestrator tasks`; resultados antigos sem esse campo são tratados
  como buscas legadas não avaliadas.
- Nenhum resultado é apagado, rejeitado ou promovido automaticamente a evidência.
- Nenhum modelo local, serviço pago, rede extra ou migração de banco é necessário.

## Verificações

`quality_review` verifica decomposição, cobertura por fonte, especificidade, duplicação,
orçamento, alinhamento idioma/site, metadados de rastreabilidade e limite de caracteres.

O benchmark `python -m intel plan benchmark` usa nove cenários offline versionados em
`intel/planner/quality_cases.json`. A suíte verifica também pontuação, briefings com mais
de um problema, sinônimos financeiros, recursos cloud sem uso e idioma de fallback.

## Interpretação

O benchmark confirma que as regras determinísticas fazem o que os casos de teste esperam.
Ele não mede qualidade semântica real das respostas das APIs. Uma consulta específica ainda
pode retornar lixo; uma consulta com poucos resultados ainda pode ser relevante; um cluster
reconhecido ainda pode ser uma interpretação errada do briefing.

As métricas de coleta devem continuar separando: total informado pela API, itens recebidos,
validados, descartados, novos e já conhecidos. A relevância dos documentos exige avaliação
humana por amostragem. Para validar demanda comercial, é necessário falar com compradores,
quantificar o problema e testar disposição a pagar.

## Preservação de dados

A Fase 6.1.1 não apaga nem reclassifica os documentos das buscas anteriores. A execução #2
com consultas genéricas continua no histórico como registro de teste e deve permanecer
pausada. Para testar o plano novo, crie uma nova execução, inspecione a prévia e confirme
as consultas antes de autorizar tráfego externo.

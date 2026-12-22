# Analisador determinístico (Fechamento para a versão 1.0)

O módulo `intel/analyzer/` lê documentos globais que possuem ocorrências em
`search_run` associadas à investigação. Ele não faz chamadas externas e não
utiliza modelos de linguagem. A versão atual 1.3.0 mantém regras lexicais determinísticas,
preserva sentenças contextuais em Markdown, separa o tipo da evidência da
natureza do documento e aplica filtros locais e conservadores para negação
próxima do gatilho lexical.

## Comando

```bash
python -m intel analyze ID_DA_INVESTIGACAO --limit-documents 500
python -m intel evidence list --investigation ID_DA_INVESTIGACAO
python -m intel evidence list --investigation ID_DA_INVESTIGACAO --type problem_report
python -m intel evidence show ID_DA_EVIDENCIA
python -m intel evidence review ID_DA_EVIDENCIA --status accepted --confirm-current-source --reason "Fonte original conferida"
python -m intel evidence history ID_DA_EVIDENCIA
python -m intel analysis runs ID_DA_INVESTIGACAO
```

O analisador aplica novamente o filtro temporal da investigação. Em `strict`,
documentos fora do período e documentos sem data quando há janela temporal são
excluídos. Em `priority`, são preservados, mas recebem uma limitação explícita
no registro da evidência.

## Classificação

O classificador `intel-deterministic-rules` versão `1.3.0` utiliza regras lexicais
em português e inglês para encontrar trechos candidatos a:

- `problem_report`
- `product_complaint`
- `feature_request`
- `negative_experience`
- `positive_experience`
- `self_promotion`
- `product_launch`
- `opinion_hypothesis`

Documentos importados manualmente podem conter dados institucionais, páginas de
produto ou preços. O analisador continua lexical: a origem manual e a falta de
verificação automática ficam explícitas nas limitações da evidência. O coletor HN
não deve produzir artificialmente informações institucionais.

São extraídos até três trechos por documento, quando há sinais lexicais. O texto
Markdown é segmentado por parágrafos e sentenças; rótulos genéricos como `## Problema`
e `### Problem / Pain Point` são anexados à sentença relevante, nunca gravados
sozinhos como evidência. Cada trecho preserva a sentença que sustenta a regra, o
cabeçalho contextual quando existente, URL, fonte, data, limitações, termos que
acionaram a regra, versão do classificador e execução de análise. Sentenças
separadas não são fundidas em um mesmo trecho apenas por pertencerem ao parágrafo.

A natureza do conteúdo (`content_kind`) é registrada separadamente do tipo de
evidência. O escopo contextual (`context_scope`) também distingue implementação
de software, fluxo empresarial, processo de projeto e contexto desconhecido;
nenhum desses escopos comprova pertencimento ao público-alvo ou demanda comercial: `technical_implementation_question`, `project_requirement`,
`project_or_idea_description`, `promotional_content` ou `unknown`. Dizer "estou
desenvolvendo" ou "I am building" não é, sozinho, autopromoção; essa classe exige
sinais explícitos de convite/divulgação comercial. Perguntas técnicas continuam
podendo conter uma dificuldade, mas a limitação deixa claro que não equivalem a
dor comprovada de comprador.

A classificação ignora destinos e rótulos de links Markdown, URLs e código inline
como gatilhos isolados. Expressões modais genéricas, como `pode ser`, não são
tratadas sozinhas como opinião. A categoria `negative_experience` exige sinais
de vivência em primeira pessoa ou contexto subjetivo, e perguntas do Stack
Exchange são identificadas como questões de implementação técnica.

A versão 1.3.0 também verifica negações locais em português e inglês. Exemplos
como `não temos problema com processo manual`, `it is not time-consuming` e
`the manual process is not a problem` deixam de acionar o gatilho negado. O
escopo da negação é limitado à oração próxima do termo; conectores adversativos
como `but`/`mas` iniciam um novo contexto. Expressões que descrevem falha, como
`not receiving invoices`, `not delivered` e `não recebe`, continuam sendo sinais
positivos de problema. Quando a mesma expressão aparece em trechos negados e
não negados, uma ocorrência não neutraliza a outra.

Esse tratamento é uma heurística de escopo curto, não análise sintática ou
compreensão semântica completa. Negação dupla, ironia, elipse, citação de terceiros
e construções complexas ainda exigem revisão da fonte original.

A força heurística (`classification_confidence`) é um indicador interno da
quantidade/especificidade dos sinais lexicais. **Não é probabilidade de verdade,
medida de frequência, prevalência do problema ou disposição de pagar.** Todas as
evidências automáticas começam com `review_status='needs_review'`.

## Idempotência e revisão humana

A identidade do trecho continua sendo o hash normalizado por documento e
investigação. Reanalisar não duplica o mesmo trecho. Evidências existentes não
são sobrescritas, sobretudo se alguém já alterou seu estado de revisão. Trechos
antigos incompletos não são reescritos automaticamente: uma reanálise pode criar
uma nova evidência contextual com hash diferente; a antiga permanece auditável e
deve ser revisada/rejeitada explicitamente quando apropriado.

Toda mudança de estado via `evidence review` gera um evento em
`evidence_review_event`, com estado anterior/novo, motivo, revisor e data. Repetir
o mesmo estado não cria evento. `evidence history ID` lista as transições desde
a instalação do histórico; o sistema não consegue reconstruir mudanças feitas
antes dessa migração.

Somente evidências `accepted` podem ser ligadas a alegações por `supports` ou
`contradicts`. Evidências `candidate`/`needs_review` podem ser relacionadas como
`context`, mas não contam como suporte/contradição; evidências `rejected` não podem
ser vinculadas. A regra é protegida na camada Python e por triggers SQLite, tanto
em INSERT quanto em UPDATE. Se uma evidência aceita passar a outro estado, alegações
e conclusões que dependiam dela voltam para `needs_review`.

## Limitações importantes

- Regras lexicais não compreendem ironia, negação dupla/complexa, contexto da
  conversa nem sinônimos não previstos. O filtro de negação cobre padrões locais
  frequentes, mas não equivale a compreensão semântica do documento inteiro.
- Uma classificação pode ser falsa positiva ou deixar passar um relato válido.
- O Hacker News é internacional e não é uma amostra representativa de pequenas
  empresas brasileiras; essa limitação só é aplicada a documentos desse provedor.
- Texto `manual_import` foi fornecido pelo usuário e não é verificado contra a
  URL automaticamente; confira a fonte original antes de aceitar a evidência.
- Resultados de busca sem hits produzem zero documentos para analisar; isso não
  significa que o mercado não tenha o problema.
- O analisador não decide se o conteúdo é verdadeiro, representativo ou comercialmente
  relevante. A força heurística não é probabilidade.
- O analisador não cria alegações, conclusões, ranking de oportunidades nem relatório.
  Esses passos exigem evidências revisadas e etapas próprias.
- `classification_current=0` indica classificação automática histórica não
  reproduzida pela versão atual; não significa que uma revisão humana tenha
  rejeitado a evidência.

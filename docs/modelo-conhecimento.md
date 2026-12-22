# Modelo de documentos, evidências, alegações e conclusões

## Princípios

1. Documento é uma unidade global de origem; evidência é uma interpretação contextualizada por investigação.
2. A mesma publicação pode aparecer em muitas buscas e investigações sem ser contada como vários documentos independentes.
3. Alegações podem ter evidências de suporte e de contradição simultaneamente.
4. Conclusões apontam para alegações; alegações apontam para evidências; evidências apontam para documentos e fontes.
5. Estados iniciais são cautelosos (`candidate`/`draft`). Persistir um registro não certifica sua verdade.

## Tabelas

| Tabela | Finalidade | Chaves importantes |
|---|---|---|
| `research_source` | Host/site de origem normalizado | `canonical_key` único |
| `search_document` | Documento global | `UNIQUE(provider, external_id)`, `source_id` |
| `search_hit` | Ocorrência em uma busca | `run_id`, `document_id` |
| `evidence` | Trecho contextual, classificação e natureza do conteúdo por investigação | `investigation_id`, `document_id`, hash da citação, `content_kind` |
| `evidence_review_event` | Histórico imutável de transições de revisão | evidência, estado anterior/novo, motivo, revisor, data |
| `claim` | Alegação ou hipótese de uma investigação | `investigation_id`, tipo e estado |
| `claim_evidence` | Relação alegação ↔ evidência | `supports`, `contradicts`, `context` |
| `conclusion` | Síntese/conclusão de uma investigação | tipo, estado e confiança opcional |
| `conclusion_claim` | Relação conclusão ↔ alegação | `supports`, `qualifies`, `contradicts` |
| `competitor` | Entidade global de empresa/produto | domínio principal ou nome canônico |
| `competitor_alias` | Nomes alternativos | chave normalizada por entidade |
| `investigation_competitor` | Relação empresa ↔ investigação | classificação, confiança e revisão |
| `competitor_link_evidence` | Evidências da classificação | suporte, contradição ou contexto |
| `competitor_fact` | Observação comparativa contextualizada | atributo, valor, status e preço opcional |
| `competitor_fact_evidence` | Evidências de cada observação | suporte, contradição ou contexto |

## Datas e hash do documento

- `published_at`: data de publicação fornecida pela fonte/provedor.
- `updated_at`: data de atualização fornecida pela fonte, quando conhecida; não é inferida.
- `collected_at`: momento da última coleta do documento nesta versão.
- `first_seen_at` e `last_seen_at`: histórico já existente, preservado.
- `content_hash`: SHA-256 de `title + NUL + text`, calculado sobre o conteúdo efetivamente armazenado.
- `language` e `country_context`: campos opcionais; permanecem nulos quando não há evidência para preenchê-los.

A tabela `research_source` identifica o host do URL do documento. O provedor de busca permanece
em `search_document.provider`, pois o serviço que descobriu um documento não é necessariamente
o site que o publicou. URLs sem host HTTP(S) recebem uma fonte de fallback `provider:<nome>`.

## Vocabulário inicial

### `evidence.evidence_type`

- `problem_report`
- `product_complaint`
- `feature_request`
- `negative_experience`
- `positive_experience`
- `self_promotion`
- `product_launch`
- `institutional_information`
- `opinion_hypothesis`

### `evidence.review_status`

`candidate`, `needs_review`, `accepted`, `rejected`.

### `evidence.content_kind`

`unknown`, `technical_implementation_question`, `project_requirement`,
`project_or_idea_description`, `promotional_content`. Essa dimensão descreve a
natureza do documento, não substitui `evidence_type` nem comprova relevância.

### `evidence_review_event`

Cada transição real registra `previous_status`, `new_status`, `reason`, `reviewer`
e `created_at`. Repetir o estado atual não cria evento. A migração não inventa um
histórico para transições anteriores à instalação desse recurso.

### `claim.claim_kind`

`fact`, `inference`, `hypothesis`.

### `claim.status`

`draft`, `needs_review`, `supported`, `contradicted`, `insufficient`.

### `claim_evidence.relation`

`supports`, `contradicts`, `context`.

### `conclusion.conclusion_type`

`finding`, `assessment`, `opportunity`, `recommendation`.

### `conclusion_claim.relation`

`supports`, `qualifies`, `contradicts`.

## Exemplo de uso na camada Python

```python
from intel import knowledge_store

# document_id deve ser um documento já coletado e salvo em search_document.
evidence_id = knowledge_store.criar_evidencia(
    conn,
    investigation_id=investigation_id,
    document_id=document_id,
    excerpt="Trecho literal encontrado no documento.",
    evidence_type="problem_report",
    theme="financeiro",
    problem="processo manual de cobrança",
    context="Comentário público",
    limitations="Relato individual; país do autor não identificado",
    classification_confidence=0.65,
)

claim_id = knowledge_store.criar_alegacao(
    conn,
    investigation_id=investigation_id,
    text="Há relatos de dificuldades no processo de cobrança.",
    claim_kind="hypothesis",
)
knowledge_store.relacionar_alegacao_evidencia(
    conn, claim_id=claim_id, evidence_id=evidence_id,
    relation="supports", rationale="O trecho descreve diretamente a dificuldade.",
)

conclusion_id = knowledge_store.criar_conclusao(
    conn,
    investigation_id=investigation_id,
    text="O tema merece investigação adicional.",
    conclusion_type="recommendation",
)
knowledge_store.relacionar_conclusao_alegacao(
    conn, conclusion_id=conclusion_id, claim_id=claim_id,
)

# Recupera conclusão → alegações → evidências → documentos/fontes.
conclusion, chain = knowledge_store.obter_cadeia_conclusao(conn, conclusion_id)
```

A camada de persistência não avalia a verdade de uma alegação nem cria relatórios.
A extração automática é feita pelo analisador e toda evidência automática exige revisão.

## Integridade da cadeia de evidências (schema v12)

- Uma relação `supports` ou `contradicts` em `claim_evidence` só pode ser criada
  com evidência em `accepted`.
- Uma evidência `candidate` ou `needs_review` pode ser vinculada como `context`,
  mas o campo `eligible_for_claim_assessment` permanece zero.
- Evidências `rejected` não podem ser vinculadas a alegações.
- As condições são verificadas no código e por triggers SQLite em inserções e
  alterações de relações.
- Quando uma evidência aceita deixa de ser aceita, alegações e conclusões que
  dependiam dela retornam a `needs_review`, evitando que uma decisão revogada
  permaneça apresentada como sustentada.
- Relações antigas não são apagadas durante a migração; alegações/conclusões
  afetadas são reabertas para revisão e a trilha original permanece auditável.

## Inteligência competitiva (schema v10)

A empresa em `competitor` é uma identidade global; sua pertinência e classificação
são específicas de cada investigação em `investigation_competitor`. `competitor_alias`
permite nomes alternativos, mas aliases que correspondem a mais de uma entidade
exigem desambiguação pelo domínio.

`competitor_link_evidence` relaciona evidências à hipótese de classificação da
empresa. `competitor_fact` guarda observações separadas (público, proposta de valor,
feature, integração, preço, posicionamento, distribuição, segurança, implantação,
suporte e limitações). `competitor_fact_evidence` liga cada observação a uma ou
mais evidências que a apoiam, contradizem ou contextualizam.

Fatos conflitantes não são atualizados por cima uns dos outros. Os fatos começam
como `candidate`; uma observação só passa a `verified` quando existe ao menos uma
evidência de suporte com `review_status='accepted'`. A classificação só passa a
`confirmed` sob a mesma condição. Isso é uma regra de workflow da aplicação; a
matriz mantém os estados visíveis e não converte campos ausentes em respostas
negativas. Consulte `docs/inteligencia-competitiva.md` para comandos e limites.

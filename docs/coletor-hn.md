# Coletor do Hacker News

O coletor é a ponte entre `orchestration_task` e o adaptador `intel.hn_search`.

## Fluxo de uma tarefa

1. O orquestrador muda a tarefa de `pending` para `running` e incrementa `attempts`.
2. `intel.collector.hn.collect_task()` procura um `search_run` previamente associado à tarefa.
3. Se não existir, chama `hn_search.search()` com `query`, `tags`, `result_limit`, `page`, `since_date`, `until_date`, `date_mode` e `investigation_id`.
4. `hn_search.search()` valida a consulta, verifica autorização, registra uma unidade de cota e chama o cliente HTTP seguro.
5. `search_store.save_run()` persiste o `search_run`, as ocorrências (`search_hit`) e documentos globais (`search_document`).
6. A busca é vinculada à tarefa através de `search_run.orchestration_task_id`.
7. O coletor devolve um resumo pequeno, persistido em `orchestration_task.result_json` quando o orquestrador conclui a tarefa.

## API Python

```python
from intel.collector.hn import collect_task

result = collect_task(
    conn,
    task_dict,  # tarefa já reivindicada; status deve ser running
    investigation_id=investigation_id,
)
```

O `task_dict` deve conter os campos da linha `orchestration_task`. O orquestrador adiciona também o `payload` decodificado.

Para testes, `fetch`, `now` e `environ` podem ser injetados. A injeção de `fetch` substitui o transporte HTTP, mas a validação, o portão de governança e o registro de cota continuam ativos.

## Associação idempotente

`search_run.orchestration_task_id` é único quando não nulo. `search_store.save_run(..., orchestration_task_id=...)` valida se a tarefa está `running`, se provedor/consulta/investigação correspondem e devolve a busca já existente caso a mesma tarefa já tenha sido persistida.

Isso protege o intervalo entre persistência local e conclusão da tarefa, mas não resolve a janela entre a resposta HTTP e a gravação em SQLite. Uma interrupção nesse intervalo pode exigir repetição explicitamente autorizada.


## Diagnóstico de recuperação

Cada `SearchResult` preserva a contagem total reportada pela API e registra os itens
recebidos, válidos, inválidos, duplicações na página e descartes pelo filtro temporal.
Na persistência, o armazenamento compara os IDs com o catálogo global e registra
documentos novos versus já conhecidos. Essas métricas são salvas em `search_run.params`
sem nova migração e são exibidas por `orchestrator tasks` e `search show`.

A taxa de ocupação da página é documentos únicos recebidos divididos pelo limite solicitado;
a taxa de documentos novos é novos documentos divididos pelos documentos únicos daquela
página. Nenhuma dessas taxas representa prevalência de mercado ou relevância semântica.

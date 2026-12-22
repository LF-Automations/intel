# Orquestrador sequencial — Fase 3

## Objetivo

A Fase 3 adicionou persistência de execuções e tarefas ordenadas no SQLite. Na Fase 4, o executor foi conectado ao coletor real do Hacker News Algolia.

## Estados

- Execução: `pending`, `running`, `paused`, `completed`, `failed`.
- Tarefa: `pending`, `running`, `completed`, `failed`, `skipped`.

Uma execução guarda o JSON imutável do plano, seu hash e a investigação correspondente. Cada consulta gera uma tarefa sequencial (`hn_search`) com chave idempotente derivada do hash do plano e da consulta.

Criar duas vezes a mesma execução para a mesma investigação e plano retorna o mesmo ID, sem duplicar tarefas.

## Comandos

Criar tarefas a partir de uma investigação existente (usa a descrição, ou o nome quando não há descrição):

```bash
python -m intel orchestrator create --investigation 1
```

Fornecer um briefing específico:

```bash
python -m intel orchestrator create \
  --investigation 1 \
  --brief "Problemas operacionais de pequenas empresas brasileiras" \
  --limit 20
```

Inspecionar o andamento:

```bash
python -m intel orchestrator status 1
python -m intel orchestrator tasks 1
```

Executar consultas do Hacker News após revisar e confirmar o texto exato que será transmitido:

```bash
python -m intel orchestrator execute 1 --max-tasks 2
```

Digite `EXECUTAR` no prompt. O lote é limitado pela cota local restante. Após um lote parcial, a execução fica `paused`; retome e execute outro lote:

```bash
python -m intel orchestrator resume 1
python -m intel orchestrator execute 1 --max-tasks 2
```

Cada tarefa executada corresponde a uma requisição do Hacker News Algolia. Veja buscas salvas com `python -m intel search runs` e resultados com `python -m intel search show ID`.

Preparar uma retomada após pausa ou falha:

```bash
python -m intel orchestrator resume 1
```

Se existirem tarefas que ficaram `running` quando o processo foi interrompido, a confirmação é obrigatória:

```bash
python -m intel orchestrator resume 1 --retry-running
```

Tarefas `failed` também precisam de confirmação explícita:

```bash
python -m intel orchestrator resume 1 --retry-failed
```

## Semântica de interrupção e idempotência

A tarefa é marcada `running` e persistida antes de chamar qualquer executor. O SQLite evita duas tarefas simultaneamente ativas na mesma execução. Em interrupção abrupta, a tarefa permanece `running`.

Não é possível garantir exatamente uma chamada HTTP quando o processo pode morrer depois de enviar a requisição e antes de salvar a resposta. Portanto, `--retry-running` é uma decisão explícita: a chamada anterior pode ter acontecido e ser repetida, consumindo outra cota. O registro da tarefa preserva tentativas e aviso de recuperação.

A criação das execuções é idempotente por `(investigation_id, plan_hash)`. O executor genérico `execute_run()` aceita handlers registrados por tipo, executa sequencialmente, interrompe no primeiro erro e permite pausa por limite de tarefas. O comando `orchestrator execute` exibe as consultas exatas e exige confirmação `EXECUTAR` antes de qualquer chamada externa. O coletor conectado é `hn_search`; consulte `docs/coletor-hn.md`.

## Migração

A migração v7 cria `orchestration_run` e `orchestration_task`. A migração v8 adiciona `search_run.orchestration_task_id` para associar a busca persistida à tarefa que a executou. As migrações não removem dados das versões anteriores.

## Limitações atuais

- Somente o tipo de tarefa `hn_search` e o provedor Hacker News Algolia têm executor nesta fase.
- Não há paralelismo, agendamento em background nem daemon.
- Cada tarefa executa uma página; paginação automática e coleta de links externos ainda não estão implementadas.
- `max_attempts` é aplicado às tarefas que falham; tarefas `running` reprogramadas após interrupção exigem confirmação explícita.
- A idempotência do armazenamento não garante exactly-once para efeitos externos.

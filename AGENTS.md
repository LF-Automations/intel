# INTEL — instruções para agentes

## Missão

Um tema genérico de entrada, uma pesquisa de mercado completa de saída. O INTEL
investiga autonomamente mercados, segmentos, compradores, processos, problemas,
concorrentes, alternativas e oportunidades solucionáveis ou apoiadas por software.
Cruza evidências e contraevidências e entrega relatório rastreável, com lacunas e
incertezas explícitas. Não transforme o produto em cadastro manual ou agregador de links.

## Restrições permanentes

- Python CLI, SQLite/FTS5, biblioteca padrão sempre que suficiente; Linux com 4 GB de RAM.
- Sem LLM local, dependência de modelos pagos ou novas despesas obrigatórias.
- IA propõe; código determinístico valida, autoriza, limita, executa e registra.
- Preserve consentimento, cotas, cooldowns e privacidade; não faça chamadas reais de API em testes.
- Preserve proveniência, versão original da evidência e revisão humana. Não promova hipóteses a fatos.
- Não confunda reclamação com demanda, popularidade com pagamento, repetição com confirmação independente, ou ausência de evidência com evidência de ausência.

## Antes de editar

- Leia `PROGRESS.md`, a especificação da tarefa (quando existir) e `docs/PROTOCOLO_REVISAO.md`.
- Confira commit, estado Git, contratos e testes reais; não presuma o estado a partir de conversas antigas.
- Declare objetivo, arquivos autorizados, critérios de aceitação e exclusões. Não amplie o escopo sem autorização.
- Preserve migrações históricas; se necessário, acrescente uma nova. Não altere dados reais durante desenvolvimento.

## Entrega

- Prefira um patch pequeno, revisável e aplicável ao checkpoint acordado; artefatos em `~/Downloads`, fora do repositório.
- Use `scripts/validar_patch.py` para baseline e suíte completa em worktree isolada. Consulte `docs/validacao-patches.md`.
- Para migrações, use os utilitários documentados em `docs/validacao-migracoes.md` e critérios específicos da tarefa.
- Informe arquivos alterados, hash, testes realmente executados, limitações e riscos. Não afirme que stubs representam a suíte real.
- Não integrar, commitar, migrar o banco real ou consumir cotas sem autorização explícita.
- Pare quando os critérios forem satisfeitos. Não faça refatorações ou otimizações não justificadas pela tarefa.

Consulte o registro público em `PROGRESS.md` e o guia de contribuição em `CONTRIBUTING.md`.

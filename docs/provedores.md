# Provedores e privacidade

Em um banco novo, todos os provedores começam desativados. As permissões e os contadores locais pertencem ao banco selecionado. Confira o estado com `python -m intel provider list`.

| Provedor | Destino | Conteúdo enviado | Credencial |
| --- | --- | --- | --- |
| `hn_algolia` | hn.algolia.com | Termos de pesquisa, filtros e paginação | Dispensada |
| `github_issues` | api.github.com | Pesquisa de issues públicas, qualificadores, datas e paginação | Dispensada |
| `stackexchange` | api.stackexchange.com | Termos, site, período, ordenação e página | Dispensada |
| `tavily` | api.tavily.com | Consultas derivadas da oportunidade e opções de busca | `TAVILY_API_KEY` |
| `groq_llm` | api.groq.com | Tema, idioma, perfil, grupos de problemas, dimensões, fontes e capacidade de consulta | `GROQ_API_KEY` |

## Controle de acesso

A CLI lê as chaves do ambiente de quem executa o processo. O arquivo [.env.example](../.env.example) só documenta os nomes. Mantenha os valores fora de commits, capturas de tela e relatórios de erro. Cada provedor pode aplicar limites e cobranças à conta usada. Confira o plano antes de autorizar uma chamada.

Para autorizar uma fonte específica, use `python -m intel provider enable hn_algolia`. Para revogar a autorização, use `python -m intel provider disable hn_algolia`. Substitua o identificador conforme a tabela. A revogação afeta chamadas futuras nesse banco.

## O que conferir antes do envio

- Leia os termos, filtros e hipóteses usados para gerar consultas. Remova nomes de clientes, dados pessoais e informações comerciais confidenciais.
- Confira as tarefas com `python -m intel orchestrator tasks 1`. Para limitar uma execução online a uma tarefa, use `python -m intel orchestrator execute 1 --max-tasks 1` com o identificador correto e confira a prévia antes de confirmar.
- O planejamento semântico com `--semantic` envia contexto à Groq. As buscas de concorrentes com Tavily podem gerar consultas adicionais de perfil. Confira `python -m intel competitors discover --help`.
- Preserve a autoria, a URL e as condições de reutilização ao compartilhar conteúdo de terceiros. Uma página encontrada pode conter informação incorreta ou instruções maliciosas.

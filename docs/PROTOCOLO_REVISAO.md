# Protocolo de revisão e integração do INTEL

Este protocolo complementa [AGENTS.md](../AGENTS.md). Vale para patches produzidos
por pessoas ou IAs, incluindo agentes no terminal. O objetivo é reduzir regressões
sem atrasar a evolução do pesquisador autônomo.

## 1. Definir a tarefa antes de codificar

Registre o problema observado, o checkpoint de origem, o comportamento esperado,
os arquivos autorizados, as exclusões e os critérios de aceitação. Identifique
contratos, chamadores e testes relevantes a partir do código existente. Se faltar
contexto material, solicite apenas o recorte necessário; não invente APIs ou schema.
Uma tarefa deve resolver um problema delimitado. Mudanças adicionais precisam de
justificativa e autorização antes de serem incorporadas.

## 2. Revisão do patch

- Compare a lista exata de arquivos com o escopo autorizado, incluindo exclusões e renomes.
- Examine o diff integral, não apenas o resumo da IA. Verifique contratos, tratamento de erros, compatibilidade, segurança, persistência e testes.
- Não aceite limpeza de código, alteração de regras de negócio ou dependências fora do escopo.
- Confira referências entre investigações, integridade das evidências, revisão humana e limites de provedores quando afetados.
- Documente o que o código não garante. Um candidato não equivale a fato confirmado; a view `evidence_document_discovery` associa documentos a ocorrências de busca, não a suporte a hipóteses, independência de fontes ou versões vistas por tarefas.
- Preserve as migrações anteriores. Não altere uma migração aplicada para corrigir comportamento futuro.

## 3. Validação automatizada

Execute somente patches previamente revisados. A partir da raiz do repositório,
com Python habitual, árvore Git limpa e patch em Downloads:

```bash
python scripts/validar_patch.py ~/Downloads/correcao.patch \
    --allow intel/modulo.py \
    --allow tests/test_modulo.py \
    --test tests.test_modulo \
    --sha256 HASH_ESPERADO
```

Exemplo ilustrativo: substitua nomes e hash pelos valores da tarefa. Repita
`--allow` para cada arquivo efetivamente autorizado. Use `--test` para os testes
direcionados relevantes quando houver; baseline e suíte completa são obrigatórias.
Veja [validacao-patches.md](validacao-patches.md) para argumentos e limites.

O utilitário cria worktree descartável fixada no commit original, confere o patch,
executa baseline e testes após aplicação, e registra logs e `resultado.json`.
Exige `git apply --check --index --whitespace=error-all`, verifica diffs e rejeita
redução da contagem de testes ou aumento de skips/falhas esperadas. Isso não prova
que os testes têm a mesma cobertura: revise também as asserções e os cenários.

A worktree e o ambiente reduzido não são sandbox. Não execute código não confiável.
O utilitário não bloqueia rede; prefira validar offline quando possível. Testes
podem usar loopback, mas devem simular APIs externas. Não forneça credenciais reais.

Em caso de falha, investigue a primeira causa, preserve os logs e faça a menor
correção pertinente. Revalide o patch revisado. Não desabilite testes nem enfraqueça
asserções para obter aprovação. Testes gerais que esperam a versão atual do schema
podem usar `len(MIGRATIONS)`; testes de migração histórica devem manter expectativas
explícitas das versões que pretendem verificar.

## 4. Migrações e backup

Primeiro valide a suíte em bancos temporários. Antes de migrar dados reais, encerre
escritores, resolva o caminho com `default_db_path()` e crie backup consistente
via `scripts/backup_db.py`. Não copie apenas o arquivo principal de um banco WAL.
Mantenha backup privado fora do Git e não o envie a modelos de IA.

Teste a migração candidata em cópia com `scripts/validar_migracao.py`, indicando
versão de origem, destino e os objetos novos autorizados. Consulte
[validacao-migracoes.md](validacao-migracoes.md) para a interface.
A ferramenta atual é conservadora: exige preservação dos objetos anteriores e
conteúdo das tabelas, integridade, FKs e idempotência. Para alterações de colunas,
backfills ou transformações, defina invariantes e validação específicos antes de
implementar. Não afrouxe a ferramenta apenas para fazer uma migração passar.

A migração real exige autorização, backup atualizado, verificação posterior e
registro do resultado. Se falhar, interrompa; diagnostique o estado antes de
repetir ou restaurar. Nunca restaure automaticamente sobre dados mais recentes.

## 5. Critérios de aprovação e integração

Aprovação requer revisão estática, escopo correto, baseline aprovada, suíte final
aprovada, testes específicos pertinentes e critérios funcionais cumpridos. Para
migrações, requer também a validação em cópia e os invariantes acordados. A suíte
completa é obrigatória no ambiente real antes de integrar; uma suíte reconstruída
com stubs é apenas evidência parcial. `git diff --check` é higiene de Git, não
prova de correção. Testes aprovados não demonstram qualidade comercial da pesquisa.

Integre somente após autorização do usuário. Confirme commit de origem, árvore
limpa e identidade SHA-256 do patch aprovado; não reaplique se já estiver presente.
Confira `git apply --check --index --whitespace=error-all`, aplique o patch e revise
o diff staged. Qualquer alteração funcional após a validação exige nova revisão e
testes. Registre o checkpoint em `PROGRESS.md` sem inventar resultados, evitando
linhas vazias excedentes no fim do arquivo. Execute `git diff --check` e
`git diff --cached --check` antes do commit; confirme commit e árvore limpa depois.
O validador nunca integra nem cria commit por conta própria.

## 6. Continuidade com recursos limitados

Compartilhe apenas a tarefa, contratos relevantes, pequenos recortes de código,
testes e erros necessários. Não envie banco, arquivos de configuração privados,
`.env`, chaves de API ou o repositório inteiro por padrão. Revise pacotes antes de
compartilhar: ausência de arquivos sensíveis não garante ausência de segredos no texto.
Separe planejamento, implementação e revisão quando isso reduzir retrabalho.
Use fixtures e respostas simuladas para testes; chamadas reais precisam de autorização,
limites locais, provedor gratuito verificado e registro de consumo. Cotas locais não
são garantia financeira. Preserve as opções de continuar sem determinado modelo.

Ao encerrar uma tarefa, entregue: objetivo, commit/base, arquivos, hash do patch,
testes escritos e efetivamente executados (com ambiente e resultado), verificações
pendentes, limitações, decisões e próximo passo. Atualize `PROGRESS.md` apenas com
resultados confirmados. Especificações técnicas devem descrever contratos, casos de
borda, critérios de parada e aceitação, sem substituir a validação prática.

## 7. Regra de encerramento

Não persiga perfeição abstrata. Se os critérios acordados forem atendidos, registre
limitações conhecidas e avance. Problemas novos devem ser priorizados pelo impacto
no objetivo: transformar um tema genérico em pesquisa de mercado autônoma,
profunda, verificável e útil para descobrir oportunidades de software.

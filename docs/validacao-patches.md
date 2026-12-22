# Validação isolada de patches (OPS-01.2)

A partir da raiz do repositório, com o ambiente Python habitual:

```bash
python scripts/validar_patch.py ~/Downloads/correcao.patch \
  --allow intel/planner/core.py \
  --allow tests/test_planner.py \
  --test tests.test_planner
```

Repita `--allow` para cada arquivo do diff. O conjunto precisa corresponder
exatamente ao escopo autorizado, incluindo arquivos antigos e novos em renomes.
`--test` é opcional e repetível; baseline e suíte completa são obrigatórias.
`--sha256` permite conferir um hash esperado; o hash efetivo sempre é registrado.
`--timeout` limita cada execução de testes (padrão: 300 segundos).
`--output-dir` escolhe o diretório externo ao repositório (padrão: ~/Downloads).

O script exige árvore limpa, copia o patch e valida em worktree descartável
fixada no commit original. Os testes recebem HOME, INTEL_DB, XDG e TMPDIR
separados e uma lista restrita de variáveis de ambiente, sem credenciais reais.
Os relatórios, logs e a cópia do patch ficam no diretório de validação.
A worktree é removida mesmo quando os testes falham, se a limpeza for possível.
O relatório JSON registra eventual falha de limpeza. O código de saída zero
indica que as verificações passaram, não autorização de integração.

Limites: somente patches previamente revisados; não é sandbox de segurança.
Não bloqueia rede nem impede código arbitrário de acessar arquivos do usuário.
Testes devem simular chamadas externas; conexões loopback são permitidas.
A validação não migra o banco real intencionalmente, não faz commit e não integra
patches. Migrações de banco real exigem validação e backup separados.
A quantidade de testes não pode diminuir, e skips/falhas esperadas não podem
crescer; esse critério não prova equivalência semântica nem cobertura suficiente.
Revisar o diff e os logs continua obrigatório. Não usar com patches não confiáveis.

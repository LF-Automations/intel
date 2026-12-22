# Exportação de contexto para agentes

Use `scripts/exportar_contexto.py` para compartilhar somente os recortes necessários
para uma tarefa, a partir de um checkpoint Git limpo. Não usa LLM, APIs ou SQLite.
Não altera o repositório. `AGENTS.md` é incluído automaticamente.

Exemplo (execute na raiz do INTEL):

```bash
python3 scripts/exportar_contexto.py \
    --task 'Revisar contrato do planejador; preservar compatibilidade' \
    --file intel/planner/research.py \
    --file tests/test_planner.py \
    --output ~/Downloads/INTEL_CONTEXTO_PLANNER.txt
```

Repita `--file` para arquivos integrais. Use `--slice CAMINHO:INICIO:FIM` para
linhas inclusivas, por exemplo `--slice intel/planner/core.py:20:80`. Inclua
`PROGRESS.md`, `docs/PROTOCOLO_REVISAO.md` ou uma especificação quando relevantes;
eles não são incluídos automaticamente. Selecione ao menos um arquivo ou recorte
além de `AGENTS.md`. Os caminhos são relativos à raiz, mesmo com `--repo`.

O limite padrão é 65536 bytes incluindo cabeçalho, regras e numeração. Ajuste com
`--max-bytes` (máximo 524288); o utilitário rejeita excesso sem truncar. Não é uma
estimativa de tokens. A leitura de cada blob tem teto de 2 MiB. O pacote inclui
commit, branch, tarefa, caminhos, intervalos e SHA-256 dos blobs originais.

A saída precisa ser um `.txt` novo fora do repositório, em diretório existente.
Somente arquivos regulares do commit são lidos: README, PROGRESS, AGENTS,
.gitignore e arquivos UTF-8 `.py`, `.md` ou `.json` em intel, tests, scripts,
docs e fases. Caminhos ocultos (exceto .gitignore), symlinks, bancos e arquivos
não versionados não são aceitos. Não há expansão de glob nem busca semântica.

**Privacidade:** a lista de formatos não garante ausência de segredos nos textos.
Revise o pacote antes de enviá-lo a uma IA. Não inclua credenciais, dados de clientes
ou informações privadas na tarefa ou nos arquivos. A ferramenta não detecta segredos
nem envia o pacote a qualquer serviço. Para novos recortes, use outro nome de saída.

Consulte [PROTOCOLO_REVISAO.md](PROTOCOLO_REVISAO.md) antes de implementar mudanças.

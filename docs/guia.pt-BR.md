# INTEL · Guia de uso

Investigue uma hipótese de mercado e confira a origem de cada evidência. O INTEL roda no computador de quem o executa. A demonstração funciona sem conta, chave de API ou conexão à internet.

## Primeira execução

Na raiz do projeto, use Bash, Python 3.12 e SQLite com FTS5. No Linux Mint, o módulo de ambientes virtuais pode exigir o pacote `python3.12-venv`.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m intel --version
bash examples/demo.sh
```

O exemplo importa uma [nota fictícia](../examples/invoice-note.txt), identifica uma reclamação e apaga o banco temporário ao sair. Procure `[needs_review] problem_report`. A pontuação indica quanto o texto corresponde a uma regra de classificação. A revisão humana determina se o trecho sustenta a hipótese.

## Reproduzir a análise e guardar os resultados

Com o ambiente virtual ativo, execute o bloco completo. Ele cria uma pasta privada em sua pasta pessoal e imprime o caminho do banco. Os números 1 abaixo são os primeiros identificadores de uma base nova.

```bash
(
  set -e
  pasta="$(mktemp -d "$HOME/intel-estudo.XXXXXXXX")"
  export INTEL_DB="$pasta/estudo.db"
  echo "Banco da pesquisa em $INTEL_DB"
  python -m intel db init
  python -m intel inv add "Conferência de faturas"
  python -m intel document add 1 --title "Nota fictícia" \
    --url https://billing.example/notes --text-file examples/invoice-note.txt
  python -m intel analyze 1
  python -m intel evidence list --investigation 1
  python -m intel evidence show 1
  python -m intel evidence history 1
)
```

A URL registra a origem declarada. A importação lê o texto local. Para reabrir o estudo, defina `INTEL_DB` com o caminho impresso, por exemplo `export INTEL_DB="$HOME/intel-estudo.XXXXXXXX/estudo.db"` substituindo os oito X. Confira com `python -m intel db info` e `python -m intel inv list`. Use `unset INTEL_DB` para voltar à configuração padrão.

## Planejar e coletar

A prévia funciona offline. Para guardar tarefas na investigação 1, selecione antes o banco do estudo.

```bash
python -m intel plan preview "Conferência de faturas" --json
python -m intel orchestrator create --investigation 1
python -m intel orchestrator tasks 1
python -m intel provider list
```

O último número em `tasks 1` identifica a execução. Criar tarefas não envia consultas. Para usar a rede, consulte [provedores e dados transmitidos](provedores.md). Revise o texto antes de confirmar qualquer envio. As comunidades técnicas cobrem apenas parte do mercado.

## Revisar e investigar

Um mesmo documento pode aparecer em várias buscas. Cada evidência associa um trecho e a versão da fonte a uma investigação. Leia o trecho no contexto original e confira a versão antes de mudar o estado. Use `python -m intel evidence review --help` para consultar os campos exigidos.

| Objetivo | Comando |
| --- | --- |
| Ver o histórico de análise | `python -m intel analysis runs 1` |
| Procurar problemas recorrentes | `python -m intel problems candidates 1` |
| Conferir agrupamentos | `python -m intel problems cluster list 1` |
| Comparar produtos | `python -m intel competitors compare --help` |
| Registrar uma hipótese a partir de um grupo | `python -m intel opportunities create --help` |
| Questionar a hipótese | `python -m intel opportunities adversarial --help` |
| Planejar um teste com potenciais compradores | `python -m intel opportunities experiment --help` |

Uma reclamação repetida em três buscas pode vir de uma única pessoa. Confira fontes independentes e registre também evidências contrárias antes de tirar conclusões comerciais.

## Proteger o banco

Sem configuração personalizada, o arquivo fica em `$XDG_DATA_HOME/intel/intel.db` ou, por padrão, `~/.local/share/intel/intel.db`. Cada usuário mantém seus próprios dados. Evite diretórios compartilhados, sincronizados ou versionados. Mantenha o banco e os arquivos auxiliares `-wal` e `-shm` em local privado.

Abrir uma base antiga pode aplicar migrações. Faça um [backup](validacao-migracoes.md) antes de atualizar. Para contribuir, consulte [os testes e utilitários](../CONTRIBUTING.md).

# Backup e validação de migrações (OPS-01.3)

Use Python e Git do ambiente habitual. Sem serviços externos ou dependências novas.
Encerre investigações e outros escritores antes de validar. Os utilitários não
migram o banco original, não restauram backups e não integram patches.

## Backup

Na raiz do projeto, resolva o caminho real com `default_db_path()` e mantenha
as cópias em diretório privado fora do repositório:

```bash
umask 077
DB="$(python3 -c 'from intel.db import default_db_path; print(default_db_path())')"
DIR="$(mktemp -d "$HOME/Downloads/intel-backup.XXXXXX")"
python3 scripts/backup_db.py --source "$DB" --output "$DIR/intel.db"
```

Usa a API de backup do SQLite, que inclui transações confirmadas no WAL.
Recusa destino existente e verifica integridade e chaves estrangeiras da cópia.
O timeout limita a fase de cópia, não o tempo total de verificação.
A leitura pode usar arquivos auxiliares WAL/SHM; não altera registros da origem.

## Validação de migração

Execute a partir de uma cópia de trabalho revisada contendo a migração candidata.
Exemplo de interface para uma origem **v20** e uma migração hipotética **v21**:

```bash
python3 scripts/validar_migracao.py --source "$DB" \
    --from-version 20 --target-version 21 --allow-object view:nova_view
```

Informe todos os objetos novos previstos (incluindo índices implícitos, se houver).
A validação cria um diretório privado com `before.db`, `after.db` e `resultado.json`.
Verifica versões, integridade, FKs, objetos antigos intactos, novos objetos exatos,
contagens e SHA-256 dos valores ordenados das tabelas existentes, preparação das
novas views e idempotência do schema e conteúdo. Não compara bytes físicos do DB.

Escopo inicial: migrações puramente aditivas. Alterações de colunas, backfills e
transformações de dados exigem um contrato e validação específicos. Aprovação
não demonstra qualidade semântica dos novos objetos nem substitui a suíte real.
Scripts não constituem sandbox; execute somente código previamente revisado.
Logs e bancos podem conter informações privadas: não envie os bancos a modelos.

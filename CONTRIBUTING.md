# Contributing to INTEL

Use a Linux checkout, Git, Python 3.12 and SQLite with FTS5. Follow the [quick start](README.md). Run the tests with no API keys or personal database paths in the environment.

1. Describe a reproducible problem using synthetic examples. Include the Python and SQLite versions and the exact command that triggered it.
2. Keep each change focused. Add a regression test and mock all external providers. Preserve the consent, quota and review boundaries.
3. Append migrations to [the ordered migration list](intel/migrations.py). Preserve existing entries. Test upgrades on disposable databases, including foreign keys and repeated startup.
4. Run `python -m unittest discover -v`, `python -m intel plan benchmark`, `bash examples/demo.sh` and `git diff --check` before submitting a pull request.

Never attach keys, private database files, raw client notes or unredacted logs. For a sensitive issue, contact the maintainer privately before sharing details. If you use AI tools, inspect their proposed changes and verify behavior locally.

## Maintenance tools

Run each script with `--help` for its arguments. Work from a clean Git checkout.

- `scripts/exportar_contexto.py` writes selected committed text and AGENTS.md to a new file outside the checkout. Review the output before sharing it.
- `scripts/validar_patch.py` tests a reviewed patch in a disposable worktree. It runs code with your permissions. Only use trusted patches.
- [Backup and migration checks](docs/validacao-migracoes.md) explain how to validate a copy of an existing database.

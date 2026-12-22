# INTEL · Local-first market research

INTEL is a Python command-line tool for investigating a market before building software. Start with a question, turn it into a research plan, and trace a potential problem back to the exact passage that suggested it.

For example, a team might complain about copying invoice rows every Friday. INTEL can flag that passage for review, preserve its source version, and help you investigate alternatives. Whether that team would pay for a solution remains an open question.

**Python 3.12 · SQLite with FTS5 · Linux · MIT**

The CLI is in Brazilian Portuguese. [Guia em português](docs/guia.pt-BR.md)

## Try it offline

From the extracted release directory or the root of a checkout, run these commands in Bash. The source version uses the Python standard library and needs no package downloads, credentials or running services.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m intel --version
bash examples/demo.sh
```

The demo imports a [synthetic note](examples/invoice-note.txt) into a temporary database, runs the classifier, prints the evidence and removes the database on exit. It never fetches the example URL. Look for these lines in the output.

```text
Por tipo: problem_report: 1
Trecho original:
This manual process is a pain point and wastes time.
```

The record starts in `needs_review`. Inspect the source, scope and version before accepting or rejecting an excerpt. The score expresses the strength of a rule match.

If your Linux distribution separates the venv module, install the matching `python3.12-venv` package or run `python3.12 -m intel --help` directly from the project root. For an installed `intel` command, run `python -m pip install .` inside the virtual environment. This optional build may download setuptools. The CLI has no third-party Python runtime dependencies.

## Plan your own investigation

Preview a plan without authorizing network access. The JSON includes the proposed queries, coverage checks, limitations and a plan hash.

```bash
python -m intel plan preview "Invoice reconciliation" --json
```

Try a fresh database in a temporary directory. The example assumes the first investigation and runs in a subshell so your existing database setting stays intact.

```bash
(
set -e
work="$(mktemp -d)"
export INTEL_DB="$work/research.db"
python -m intel db init
python -m intel inv add "Invoice reconciliation"
python -m intel orchestrator create --investigation 1
python -m intel orchestrator tasks 1
python -m intel document add 1 --title "Synthetic workflow note" \
  --url https://billing.example/notes --text-file examples/invoice-note.txt
python -m intel analyze 1
python -m intel evidence show 1
python -m intel evidence history 1
echo "Example database saved in $work"
)
```

Creating a run stores tasks. It does not execute them. Use `python -m intel --help` to explore competitor comparisons, problem clusters, opportunity hypotheses and experiments. To keep long-term work, set `INTEL_DB` to a permanent path outside your checkout.

## Storage and external services

Each installation uses a local SQLite file. Running INTEL does not connect to the maintainer’s computer or share a central database.

The default database is `$XDG_DATA_HOME/intel/intel.db`, falling back to `~/.local/share/intel/intel.db`. Opening an existing notebook can apply pending migrations. [Back up a database](docs/validacao-migracoes.md) before upgrading. Keep the database and WAL files private.

All providers start disabled in a fresh database. Inspect `python -m intel provider list` before enabling one. Consent and usage counters belong to the selected database. Follow the [provider guide](docs/provedores.md) for details.

| Optional feature | Provider IDs | Data sent |
| --- | --- | --- |
| Public discussions and issues | `hn_algolia`, `github_issues`, `stackexchange` | Search terms, filters and pagination |
| Web search for competitors | `tavily` | Queries and search options, using `TAVILY_API_KEY` |
| Semantic planning | `groq_llm` | Topic and summarized plan metadata, using `GROQ_API_KEY` |

INTEL reads environment variables directly. [.env.example](.env.example) documents the names. The application does not load it automatically. Keep keys out of code, shell history and issue reports. Local quotas cannot determine your provider billing plan. Check your account limits before making requests.

## How it works

| Stage | Code | Result |
| --- | --- | --- |
| Plan | [planner](intel/planner/) | Deterministic questions and queries with optional semantic enrichment |
| Collect | [orchestrator](intel/orchestrator/) and [collector](intel/collector/) | Resumable tasks, provider checks and persisted results |
| Interpret | [analyzer](intel/analyzer/) and [source versions](intel/source_versions.py) | Candidate excerpts with a version trail |
| Review | [knowledge store](intel/knowledge_store.py) and [problems](intel/problems/) | Review decisions and links between evidence, claims and clusters |
| Investigate | [competitors](intel/competitors/) and [opportunities](intel/opportunities/) | Alternatives, uncertainties and tracked experiments |

**Limits.** Technical communities represent a narrow sample. Repeated posts can describe the same incident. A lexical match can miss context, and a manually supplied URL does not authenticate its text. Verify original sources and seek independent buyer evidence before making commercial decisions.

## Development

```bash
python -m unittest discover -v
python -m intel plan benchmark
```

The tests use temporary databases and simulated external APIs. Some HTTP tests open a local loopback server. Git is required for the repository tooling tests. The benchmark covers planner regressions. It does not measure market accuracy.

[Contributing](CONTRIBUTING.md) · [Release notes](CHANGELOG.md) · [MIT license](LICENSE)

The license covers the project code and accompanying original material. Check source-specific terms before sharing collected content.

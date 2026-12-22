#!/usr/bin/env bash
# Isolate all demo writes, even when INTEL_DB already points to a real database.
set -euo pipefail
cd "$(dirname "$0")/.."
demo_dir="$(mktemp -d)"
trap 'rm -rf -- "$demo_dir"' EXIT
export INTEL_DB="$demo_dir/demo.db"
unset GROQ_API_KEY TAVILY_API_KEY
python -m intel db init
python -m intel inv add "Invoice reconciliation"
python -m intel document add 1 --title "Synthetic workflow note" \
  --url https://billing.example/notes --text-file examples/invoice-note.txt
python -m intel analyze 1
python -m intel evidence list --investigation 1
python -m intel evidence show 1

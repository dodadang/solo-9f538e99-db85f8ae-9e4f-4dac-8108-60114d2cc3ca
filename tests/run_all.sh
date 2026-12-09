#!/usr/bin/env bash
# Run the full local verification battery (selftest + randomized fuzz).
# Locates an Icarus/Yosys toolchain on PATH or in the user-local micromamba
# env used during development.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ -x "$HOME/tools/simenv/bin/vvp" ]; then
  export PATH="$HOME/tools/simenv/bin:$PATH"
fi

command -v vvp   >/dev/null 2>&1 || { echo "ERROR: vvp (Icarus Verilog) not found"; exit 2; }
command -v iverilog >/dev/null 2>&1 || { echo "ERROR: iverilog not found"; exit 2; }
command -v yosys >/dev/null 2>&1 || { echo "WARNING: yosys not found; synthesis stats will be unavailable"; }

export PYTHONPATH="$ROOT/tools${PYTHONPATH:+:$PYTHONPATH}"

echo "== selftest =="
python3 "$ROOT/tests/selftest.py"

echo "== fuzz (80 random jobs) =="
python3 "$ROOT/tests/fuzz.py" 20261209 80

#!/usr/bin/env bash
# Build the Icarus Verilog simulation executable for the cursor overlay TB.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IVERILOG_BIN="${IVERILOG:-iverilog}"
VVP_BIN="${VVP:-vvp}"
mkdir -p "$ROOT/sim"
"$IVERILOG_BIN" -g2012 -Wall -o "$ROOT/sim/cursor_sim.vvp" \
  "$ROOT/rtl/cursor_overlay.v" \
  "$ROOT/rtl/tile_rom.v" \
  "$ROOT/rtl/cursor_system.v" \
  "$ROOT/tb/cursor_tb.v"
echo "Built $ROOT/sim/cursor_sim.vvp (runtime: $VVP_BIN)"

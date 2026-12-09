#!/usr/bin/env python3
"""
Synthesis statistics for cursor_overlay using Yosys.

Runs `yosys synth -top cursor_overlay; stat -json` on the actual RTL and
extracts:
  * latch_count : number of inferred latch cells (must be 0)
  * ff_bits     : total flip-flop bits (each tech-mapped $_DFF*/$_SDFF* cell
                  is one bit; the design budget is 700)
The result is cached by the service because the RTL is fixed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
RTL = REPO_ROOT / "rtl" / "cursor_overlay.v"
CACHE = Path(__file__).resolve().parent / "synth_stats.json"
FF_BUDGET = 700


def _cached_stats() -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(CACHE.read_text())
        data["source"] = "cached-yosys-run"
        return data
    except (OSError, json.JSONDecodeError):
        return None


def _extract_json_block(text: str) -> Optional[dict]:
    marker = '{\n   "creator"'
    start = text.find(marker)
    if start < 0:
        start = text.find('"creator"')
        if start < 0:
            return None
        start = text.rfind("{", 0, start)
        if start < 0:
            return None
    else:
        start = start
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except json.JSONDecodeError:
                        return None
    return None


def _collect_live(yosys_bin: Optional[str] = None, timeout: int = 180) -> Optional[Dict[str, Any]]:
    yosys = yosys_bin or os.environ.get("YOSYS") or shutil.which("yosys")
    if not yosys or not Path(yosys).exists():
        return None

    script = (
        f"read_verilog {RTL}\n"
        "synth -top cursor_overlay\n"
        "stat -json\n"
    )
    try:
        proc = subprocess.run(
            [yosys, "-p", script],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None

    data = _extract_json_block(proc.stdout)
    if data is None:
        return None

    mod = data.get("modules", {}).get("\\cursor_overlay", {})
    by_type = mod.get("num_cells_by_type", {})
    ff_bits = 0
    latch_count = 0
    for ctype, count in by_type.items():
        cu = ctype.upper()
        if "LATCH" in cu:
            latch_count += int(count)
        if "DFF" in cu:
            # Tech-mapped DFF/SDFF cells are 1-bit.  Multi-bit raw $dff/$ff
            # cells carry a WIDTH parameter and are not expected after synth.
            ff_bits += int(count)

    return {
        "available": True,
        "module": "cursor_overlay",
        "tool": "yosys",
        "source": "live-yosys",
        "latch_count": latch_count,
        "ff_bits": ff_bits,
        "ff_budget": FF_BUDGET,
        "zero_latches": latch_count == 0,
        "within_budget": ff_bits <= FF_BUDGET,
        "dff_cells_by_type": {
            k: v for k, v in by_type.items() if "DFF" in k.upper()
        },
        "latch_cells_by_type": {
            k: v for k, v in by_type.items() if "LATCH" in k.upper()
        },
    }


def collect_stats(yosys_bin: Optional[str] = None, timeout: int = 180) -> Dict[str, Any]:
    live = _collect_live(yosys_bin, timeout)
    if live is not None:
        return live
    cached = _cached_stats()
    if cached is not None:
        return cached
    return {
        "available": False,
        "latch_count": None,
        "ff_bits": None,
        "ff_budget": FF_BUDGET,
        "within_budget": None,
        "message": "yosys unavailable and no cached synthesis stats",
    }


if __name__ == "__main__":
    stats = collect_stats()
    print(json.dumps(stats, indent=2))
    if stats.get("ff_bits") is None:
        raise SystemExit(1)

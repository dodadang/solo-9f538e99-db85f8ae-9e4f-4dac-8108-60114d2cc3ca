#!/usr/bin/env python3
"""
Job runner for the cursor overlay verification service.

Turns an API request (tile table + total beats + per-beat rewrite/reset
events) into a self-contained simulation job:

  1. validate and normalise the request,
  2. write tiles.hex / cfg.hex / rst.hex for the Verilog testbench,
  3. run the compiled Icarus Verilog simulation of the REAL RTL
     (rtl/cursor_overlay.v + rtl/tile_rom.v + tb/cursor_tb.v),
  4. parse trace.tsv / frames.txt,
  5. pair ROM reads with their one-beat-late data,
  6. cross-check every output against tools/refmodel.py,
  7. attach cached Yosys latch/FF statistics.

The returned frame images and per-cycle outputs come from the RTL simulation
logs; the Python model is only a verification oracle.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from refmodel import (
    BLANK,
    FRAME_BEATS,
    HEIGHT,
    LINE_BEATS,
    MAX_CYCLES,
    NSLOTS,
    NTILES,
    TILE_H,
    TILE_W,
    CfgEvent,
    decode_tiles,
    frames_from_outputs,
    pack_cfg_word,
    pack_row_word,
    simulate,
    validate_cfg_event,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SIM_BIN = REPO_ROOT / "sim" / "cursor_sim.vvp"
RTL_FILES = [
    REPO_ROOT / "rtl" / "cursor_overlay.v",
    REPO_ROOT / "rtl" / "tile_rom.v",
    REPO_ROOT / "rtl" / "cursor_system.v",
    REPO_ROOT / "tb" / "cursor_tb.v",
]
JOB_TIMEOUT_S = 180


class JobError(Exception):
    def __init__(self, status: int, message: str, details: Any = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.details = details


@dataclass
class JobSpec:
    cycles: int
    tiles: List[List[List[int]]]
    rst_vec: List[int]
    cfg_vec: List[Optional[CfgEvent]]
    initial_reset: bool = True
    initial_reset_cycles: int = 1
    include_trace: bool = True
    raw_events: List[Dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Request normalisation / validation
# ---------------------------------------------------------------------------

def _as_event_list(value: Any) -> List[Dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise JobError(400, "events must be a list")
    out: List[Dict[str, Any]] = []
    for ev in value:
        if isinstance(ev, dict):
            out.append(ev)
        elif isinstance(ev, (list, tuple)):
            # Compact forms:
            #   [cycle, "cfg", slot, enable, tile, x0, y0]
            #   [cycle, "reset", duration?]
            if len(ev) >= 2 and isinstance(ev[0], int):
                kind = str(ev[1]).lower()
                if kind in ("cfg", "config", "write") and len(ev) >= 7:
                    out.append(
                        {
                            "cycle": ev[0],
                            "type": "cfg",
                            "slot": ev[2],
                            "enable": ev[3],
                            "tile": ev[4],
                            "x0": ev[5],
                            "y0": ev[6],
                        }
                    )
                elif kind in ("reset", "rst"):
                    out.append(
                        {
                            "cycle": ev[0],
                            "type": "reset",
                            "duration": ev[2] if len(ev) > 2 else 1,
                        }
                    )
                else:
                    raise JobError(400, f"unrecognised compact event: {ev!r}")
            else:
                raise JobError(400, f"event must be an object or compact array: {ev!r}")
        else:
            raise JobError(400, f"bad event entry: {ev!r}")
    return out


def _canonical_cfg(ev: Dict[str, Any]) -> Dict[str, Any]:
    """Accept common field-name aliases and return canonical cfg fields."""
    def pick(*keys: str) -> Any:
        for k in keys:
            if k in ev and ev[k] is not None:
                return ev[k]
        raise JobError(400, f"cfg event missing one of {keys}: {ev!r}")

    enable = ev.get("enable", ev.get("enabled", ev.get("en", False)))
    if isinstance(enable, str):
        enable = enable.lower() in ("1", "true", "yes", "on")
    return {
        "cycle": int(pick("cycle", "cyc", "c")),
        "slot": int(pick("slot", "slot_id", "slot_index", "index")),
        "enable": bool(enable),
        "tile": int(pick("tile", "tile_id", "tile_number", "tileid")),
        "x0": int(pick("x0", "x", "x_origin", "left")),
        "y0": int(pick("y0", "y", "y_origin", "top")),
    }


def _canonical_reset(ev: Dict[str, Any]) -> Dict[str, Any]:
    def pick(*keys: str, default: Any = None) -> Any:
        for k in keys:
            if k in ev and ev[k] is not None:
                return ev[k]
        return default

    cycle = pick("cycle", "cyc", "c")
    if cycle is None:
        raise JobError(400, f"reset event needs cycle: {ev!r}")
    duration = pick("duration", "cycles", "pulse", "length", default=1)
    return {"cycle": int(cycle), "duration": int(duration)}


def normalise_request(payload: Dict[str, Any]) -> JobSpec:
    if not isinstance(payload, dict):
        raise JobError(400, "request body must be a JSON object")

    cycles = payload.get("cycles", payload.get("total_cycles", payload.get("beats", 736)))
    try:
        cycles = int(cycles)
    except (TypeError, ValueError):
        raise JobError(400, f"cycles must be an integer, got {cycles!r}")
    if not 1 <= cycles <= MAX_CYCLES:
        raise JobError(400, f"cycles must be between 1 and {MAX_CYCLES} (got {cycles})")

    tiles_raw = None
    for key in ("tiles", "tile_table", "tile_table_data", "tiles_hex", "tile_rows", "rom"):
        if key in payload and payload[key] is not None:
            tiles_raw = payload[key]
            break
    try:
        tiles = decode_tiles(tiles_raw)
    except ValueError as exc:
        raise JobError(400, str(exc))

    include_trace = bool(payload.get("include_trace", True))
    initial_reset = bool(payload.get("initial_reset", True))
    try:
        initial_reset_cycles = int(payload.get("initial_reset_cycles", 1))
    except (TypeError, ValueError):
        raise JobError(400, "initial_reset_cycles must be an integer")
    if not 0 <= initial_reset_cycles <= 16:
        raise JobError(400, "initial_reset_cycles must be in 0..16")

    # Gather cfg / reset events from the unified stream and the shortcut lists.
    cfg_events: List[Dict[str, Any]] = []
    reset_events: List[Dict[str, Any]] = []

    for ev in _as_event_list(payload.get("events", [])):
        kind = str(ev.get("type", ev.get("kind", ""))).lower()
        if kind in ("cfg", "config", "write", "rewrite", "slot_write"):
            cfg_events.append(ev)
        elif kind in ("reset", "rst", "reset_pulse"):
            reset_events.append(ev)
        else:
            # Untyped event: infer from the available alias fields.
            try:
                _canonical_cfg(ev)
                cfg_events.append(ev)
            except JobError:
                try:
                    _canonical_reset(ev)
                    reset_events.append(ev)
                except JobError:
                    raise JobError(
                        400,
                        f"event {ev!r} has no recognised type; use type 'cfg' or 'reset'",
                    )

    for key in ("config_events", "cfg_events", "rewrite_events", "writes"):
        for ev in _as_event_list(payload.get(key, [])):
            ev = dict(ev)
            ev.setdefault("type", "cfg")
            cfg_events.append(ev)
    for key in ("reset_events", "rst_events", "resets"):
        for ev in _as_event_list(payload.get(key, [])):
            ev = dict(ev)
            ev.setdefault("type", "reset")
            reset_events.append(ev)

    # Build per-cycle vectors (sized to MAX_CYCLES for the TB memories).
    rst_vec = [0] * MAX_CYCLES
    cfg_vec: List[Optional[CfgEvent]] = [None] * MAX_CYCLES

    if initial_reset and initial_reset_cycles > 0:
        for c in range(min(initial_reset_cycles, cycles)):
            rst_vec[c] = 1

    for raw_ev in reset_events:
        ev = _canonical_reset(raw_ev)
        c, dur = ev["cycle"], ev["duration"]
        if not 0 <= c < cycles:
            raise JobError(400, f"reset event cycle {c} outside 0..{cycles - 1}")
        if dur < 1 or dur > 100:
            raise JobError(400, f"reset duration {dur} out of range 1..100")
        for cc in range(c, min(c + dur, cycles)):
            rst_vec[cc] = 1

    seen_cfg_cycles: Dict[int, int] = {}
    for raw_ev in cfg_events:
        ev = _canonical_cfg(raw_ev)
        c = ev["cycle"]
        if not 0 <= c < cycles:
            raise JobError(400, f"cfg event cycle {c} outside 0..{cycles - 1}")
        if c in seen_cfg_cycles:
            raise JobError(
                400,
                f"at most one slot may be rewritten per beat; "
                f"two cfg events at cycle {c} (slots {seen_cfg_cycles[c]} and {ev['slot']})",
            )
        cev = CfgEvent(ev["slot"], ev["enable"], ev["tile"], ev["x0"], ev["y0"])
        # Range validation shared with the reference model.
        try:
            validate_cfg_event(
                {
                    "slot": cev.slot, "enable": cev.en, "tile": cev.tile,
                    "x0": cev.x0, "y0": cev.y0,
                },
                c,
            )
        except ValueError as exc:
            raise JobError(400, str(exc))
        seen_cfg_cycles[c] = cev.slot
        cfg_vec[c] = cev

    return JobSpec(
        cycles=cycles,
        tiles=tiles,
        rst_vec=rst_vec,
        cfg_vec=cfg_vec,
        initial_reset=initial_reset,
        initial_reset_cycles=initial_reset_cycles,
        include_trace=include_trace,
        raw_events=cfg_events + reset_events,
    )


# ---------------------------------------------------------------------------
# Simulation binary
# ---------------------------------------------------------------------------

def _resolve_tool(env_name: str, *candidates: str) -> Optional[str]:
    exe = os.environ.get(env_name)
    if exe and Path(exe).exists():
        return exe
    found = shutil.which(env_name.lower()) or shutil.which(Path(env_name).name)
    if found:
        return found
    for cand in candidates:
        if Path(cand).exists():
            return cand
    return None


def ensure_sim_binary() -> Path:
    """Compile the testbench with Icarus if the vvp executable is missing."""
    if DEFAULT_SIM_BIN.exists():
        newest_rtl = max(p.stat().st_mtime for p in RTL_FILES)
        if DEFAULT_SIM_BIN.stat().st_mtime >= newest_rtl:
            return DEFAULT_SIM_BIN
    iverilog = _resolve_tool("IVERILOG", "/usr/bin/iverilog", "/usr/local/bin/iverilog")
    if not iverilog:
        raise JobError(
            500,
            "simulation binary missing and iverilog not found; "
            "build with tools/build_sim.sh or set IVERILOG/VVP",
        )
    DEFAULT_SIM_BIN.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        iverilog, "-g2012", "-o", str(DEFAULT_SIM_BIN),
        *[str(p) for p in RTL_FILES[:3]],
        str(RTL_FILES[3]),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise JobError(500, "RTL compilation failed", proc.stderr[-4000:])
    return DEFAULT_SIM_BIN


def write_job_files(spec: JobSpec, jobdir: Path) -> None:
    jobdir.mkdir(parents=True, exist_ok=True)

    # tiles.hex : 64 rows in ROM address order tile*4+row.
    with (jobdir / "tiles.hex").open("w") as f:
        for t in range(NTILES):
            for r in range(TILE_H):
                f.write(f"{pack_row_word(spec.tiles[t][r]):08x}\n")

    # rst.hex / cfg.hex : exactly MAX_CYCLES lines so $readmemh is satisfied.
    with (jobdir / "rst.hex").open("w") as f:
        for c in range(MAX_CYCLES):
            f.write(f"{spec.rst_vec[c]}\n")
    with (jobdir / "cfg.hex").open("w") as f:
        for c in range(MAX_CYCLES):
            f.write(f"{pack_cfg_word(spec.cfg_vec[c]):06x}\n")


# ---------------------------------------------------------------------------
# Log parsing
# ---------------------------------------------------------------------------

def _hex_int(s: str) -> Optional[int]:
    s = s.strip()
    if not s or set(s.lower()) <= {"x", "z"}:
        return None
    try:
        return int(s, 16)
    except ValueError:
        return None


def parse_trace(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with path.open() as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            p = line.split("\t")
            if len(p) != 16:
                raise JobError(500, f"malformed trace line ({len(p)} fields): {line!r}")
            rows.append(
                {
                    "cycle": int(p[0]),
                    "rst": int(p[1]),
                    "cfg_valid": int(p[2]),
                    "cfg_slot": int(p[3]),
                    "cfg_en": int(p[4]),
                    "cfg_tile": int(p[5]),
                    "cfg_x0": int(p[6], 10) if p[6] not in ("x", "z") else None,
                    "cfg_y0": int(p[7], 10) if p[7] not in ("x", "z") else None,
                    "de": int(p[8]),
                    "pixel": _hex_int(p[9]) if _hex_int(p[9]) is not None else 0,
                    "pixel_hex": p[9],
                    "line": int(p[10]),
                    "beat": int(p[11]),
                    "frame": int(p[12]),
                    "rom_addr_hex": p[13],
                    "rom_addr": _hex_int(p[13]),
                    "rom_data_hex": p[14],
                    "rom_data": _hex_int(p[14]),
                    "rom_rd": int(p[15]),
                }
            )
    return rows


def parse_frames(path: Path) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    if not path.exists():
        return frames
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("FRAME"):
            parts = line.split()
            seq = int(parts[1]) if len(parts) > 1 else len(frames)
            fcnt = int(parts[2]) if len(parts) > 2 else seq
            rows: List[str] = []
            i += 1
            while i < len(lines) and len(rows) < HEIGHT:
                row = lines[i].strip()
                if row.startswith("FRAME"):
                    break
                if row:
                    if len(row) != 32 or any(ch not in "0123456789abcdef" for ch in row):
                        raise JobError(500, f"malformed frame row: {row!r}")
                    rows.append(row)
                i += 1
            if len(rows) != HEIGHT:
                raise JobError(500, f"frame {seq} has {len(rows)} rows, expected {HEIGHT}")
            frames.append({"seq": seq, "frame_counter": fcnt, "rows": rows})
        else:
            i += 1
    return frames


def decode_word_pixels(word: int) -> List[int]:
    return [(word >> (4 * k)) & 0xF for k in range(TILE_W)]


def build_rom_reads(trace: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    reads: List[Dict[str, Any]] = []
    for i, r in enumerate(trace):
        if not r["rom_rd"]:
            continue
        addr = r["rom_addr"] if r["rom_addr"] is not None else 0
        slot = r["beat"] - 1  # fixed scheduler map: beat 1..8 -> slot 0..7
        tile = (addr >> 2) & 0xF
        row = addr & 0x3
        nxt = trace[i + 1] if i + 1 < len(trace) else None
        data = nxt["rom_data"] if nxt is not None else None
        data_hex = f"{data:08x}" if data is not None else None
        reads.append(
            {
                "cycle": r["cycle"],
                "slot": slot,
                "tile": tile,
                "row": row,
                "addr": addr,
                "addr_hex": f"{addr:02x}",
                "data": data_hex,
                "pixels": decode_word_pixels(data) if data is not None else None,
            }
        )
    return reads


# ---------------------------------------------------------------------------
# Verification against the independent reference model
# ---------------------------------------------------------------------------

def verify(spec: JobSpec, trace: List[Dict[str, Any]],
           rtl_frames: List[Dict[str, Any]],
           rom_reads: List[Dict[str, Any]]) -> Dict[str, Any]:
    ref_out, ref_rom = simulate(spec.tiles, spec.rst_vec, spec.cfg_vec, spec.cycles)
    ref_frames = frames_from_outputs(ref_out)

    mismatches: List[Dict[str, Any]] = []

    # 1) Per-cycle video / coordinates.
    if len(trace) != len(ref_out):
        mismatches.append(
            {"kind": "cycle_count", "rtl": len(trace), "reference": len(ref_out)}
        )
    for r, o in zip(trace, ref_out):
        for key in ("rst", "de", "pixel", "line", "beat", "frame"):
            if r[key] != o[key]:
                mismatches.append(
                    {
                        "kind": "cycle_output",
                        "cycle": r["cycle"],
                        "field": key,
                        "rtl": r[key],
                        "reference": o[key],
                    }
                )
                if len(mismatches) >= 25:
                    break
        if len(mismatches) >= 25:
            break

    # 2) Completed frame images (RTL testbench file vs functional model).
    frames_match = [f["rows"] for f in rtl_frames] == [f["rows"] for f in ref_frames]
    if not frames_match:
        for idx, (a, b) in enumerate(zip(rtl_frames, ref_frames)):
            if a["rows"] != b["rows"]:
                for y, (ra, rb) in enumerate(zip(a["rows"], b["rows"])):
                    if ra != rb:
                        mismatches.append(
                            {
                                "kind": "frame_row",
                                "frame_seq": a["seq"],
                                "row": y,
                                "rtl": ra,
                                "reference": rb,
                            }
                        )
                        break
                break
        if len(rtl_frames) != len(ref_frames):
            mismatches.append(
                {"kind": "frame_count", "rtl": len(rtl_frames),
                 "reference": len(ref_frames)}
            )

    # 3) ROM read schedule + returned data.
    rom_mismatches = 0
    if len(rom_reads) != len(ref_rom):
        rom_mismatches += 1
        mismatches.append(
            {"kind": "rom_read_count", "rtl": len(rom_reads),
             "reference": len(ref_rom)}
        )
    for rr, er in zip(rom_reads, ref_rom):
        for key in ("cycle", "slot", "tile", "row", "addr"):
            if rr[key] != er[key]:
                rom_mismatches += 1
                mismatches.append(
                    {"kind": "rom_read", "cycle": rr["cycle"], "field": key,
                     "rtl": rr[key], "reference": er[key]}
                )
        if rr["data"] is not None:
            if int(rr["data"], 16) != er["data"]:
                rom_mismatches += 1
                mismatches.append(
                    {"kind": "rom_data", "cycle": rr["cycle"],
                     "rtl": rr["data"], "reference": f"{er['data']:08x}"}
                )
        if len(mismatches) >= 25:
            break

    return {
        "reference": "tools/refmodel.py (independent cycle-accurate model)",
        "matches": not mismatches,
        "cycle_outputs_checked": min(len(trace), len(ref_out)),
        "frames_checked": len(rtl_frames),
        "rom_reads_checked": len(rom_reads),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }


# ---------------------------------------------------------------------------
# Top-level job execution
# ---------------------------------------------------------------------------

def run_simulation(payload: Dict[str, Any],
                  synth_stats: Optional[Dict[str, Any]] = None,
                  keep_job: bool = False,
                  job_root: Optional[str] = None) -> Dict[str, Any]:
    spec = normalise_request(payload)
    sim_bin = ensure_sim_binary()
    vvp = os.environ.get("VVP") or shutil.which("vvp") or "/usr/bin/vvp"
    if not Path(vvp).exists():
        raise JobError(500, "vvp (Icarus runtime) not found; install iverilog")

    job_id = uuid.uuid4().hex[:12]
    root = Path(job_root or os.environ.get("CURSOR_JOB_ROOT", tempfile.gettempdir()))
    jobdir = root / f"cursor_job_{job_id}"
    write_job_files(spec, jobdir)

    started = time.time()
    proc = None
    try:
        proc = subprocess.run(
            [vvp, str(sim_bin), f"+CYCLES={spec.cycles}"],
            cwd=str(jobdir),
            capture_output=True,
            text=True,
            timeout=JOB_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        shutil.rmtree(jobdir, ignore_errors=True)
        raise JobError(504, f"simulation timed out after {JOB_TIMEOUT_S}s")

    elapsed = time.time() - started
    stdout, stderr = proc.stdout or "", proc.stderr or ""

    if proc.returncode != 0 or "TB_DONE" not in stdout:
        details = (stdout + "\n" + stderr)[-4000:]
        if not keep_job:
            shutil.rmtree(jobdir, ignore_errors=True)
        raise JobError(
            500,
            "RTL simulation failed (vvp returned non-zero or testbench did not finish)",
            details={"job_dir": str(jobdir), "log": details},
        )

    try:
        trace = parse_trace(jobdir / "trace.tsv")
        rtl_frames = parse_frames(jobdir / "frames.txt")
        rom_reads = build_rom_reads(trace)
        verification = verify(spec, trace, rtl_frames, rom_reads)
    except JobError:
        if keep_job:
            raise
        shutil.rmtree(jobdir, ignore_errors=True)
        raise

    frames_out = []
    for fr in rtl_frames:
        pixels = [[int(ch, 16) for ch in row] for row in fr["rows"]]
        frames_out.append(
            {
                "seq": fr["seq"],
                "frame": fr["frame_counter"],
                "rows": fr["rows"],
                "pixels": pixels,
            }
        )

    outputs = [
        {
            "cycle": r["cycle"],
            "rst": r["rst"],
            "de": r["de"],
            "pixel": r["pixel"],
            "line": r["line"],
            "beat": r["beat"],
            "frame": r["frame"],
        }
        for r in trace
    ]

    result: Dict[str, Any] = {
        "ok": True,
        "verified": verification["matches"],
        "job_id": job_id,
        "elapsed_s": round(elapsed, 3),
        "cycles": spec.cycles,
        "timing": {
            "clock_domain": "single",
            "reset": "synchronous active-high",
            "slots": NSLOTS,
            "tiles": NTILES,
            "tile_width": TILE_W,
            "tile_height": TILE_H,
            "canvas_width": 32,
            "canvas_height": HEIGHT,
            "blank_beats_per_line": BLANK,
            "active_beats_per_line": 32,
            "line_beats": LINE_BEATS,
            "lines_per_frame": HEIGHT,
            "frame_beats": FRAME_BEATS,
            "rom_row_bits": 32,
            "rom_read_latency_beats": 1,
        },
        "frame_count": len(frames_out),
        "frames": frames_out,
        "outputs": outputs,
        "rom_read_count": len(rom_reads),
        "rom_reads": rom_reads,
        "verification": verification,
        "synthesis": synth_stats or {},
        "warnings": [],
    }

    if spec.include_trace:
        result["trace"] = [
            [
                r["cycle"], r["rst"], r["cfg_valid"], r["cfg_slot"], r["cfg_en"],
                r["cfg_tile"], r["cfg_x0"], r["cfg_y0"], r["de"], r["pixel"],
                r["line"], r["beat"], r["frame"], r["rom_addr_hex"],
                r["rom_data_hex"], r["rom_rd"],
            ]
            for r in trace
        ]

    # Surface Icarus warnings (e.g. readmemh short files are avoided by padding).
    for line in (stderr + stdout).splitlines():
        if "WARNING" in line or "Warning" in line:
            if "functions return value" not in line and "$value$plusargs" not in line:
                result["warnings"].append(line.strip())

    if keep_job:
        result["job_dir"] = str(jobdir)
    else:
        shutil.rmtree(jobdir, ignore_errors=True)

    return result


def main() -> None:
    """CLI: run a request JSON file and print the result JSON."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="Run a cursor overlay RTL simulation job")
    ap.add_argument("request", help="path to request JSON (use '-' for stdin)")
    ap.add_argument("--out", help="write result JSON to this file")
    ap.add_argument("--keep", action="store_true", help="keep the job directory")
    ap.add_argument("--no-synth", action="store_true")
    args = ap.parse_args()

    if args.request == "-":
        payload = json.load(sys.stdin)
    else:
        payload = json.loads(Path(args.request).read_text())

    stats = None
    if not args.no_synth:
        from synth_stats import collect_stats
        stats = collect_stats()

    try:
        result = run_simulation(payload, synth_stats=stats, keep_job=args.keep)
    except JobError as exc:
        print(json.dumps({"ok": False, "error": exc.message,
                          "status": exc.status, "details": exc.details}, indent=2),
              file=sys.stderr)
        sys.exit(1)

    text = json.dumps(result, indent=2)
    if args.out:
        Path(args.out).write_text(text)
        print(f"wrote {args.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Randomised differential test: generate many legal request payloads and run the
real RTL; every job must (a) complete and (b) match the independent reference
on all 3000-ish cycle outputs, all frames and all ROM reads.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from jobrun import run_simulation  # noqa: E402
from synth_stats import collect_stats  # noqa: E402


def random_tiles(rng: random.Random) -> list:
    mode = rng.randrange(4)
    tiles = [[[0] * 8 for _ in range(4)] for _ in range(16)]
    for t in range(16):
        for r in range(4):
            for k in range(8):
                if mode == 0:
                    tiles[t][r][k] = rng.randrange(16)          # fully random
                elif mode == 1:
                    tiles[t][r][k] = rng.choice([0, 0, 0, rng.randrange(1, 16)])
                elif mode == 2:
                    tiles[t][r][k] = (t + r * 4 + k) % 16      # structured
                else:
                    tiles[t][r][k] = rng.choice([0, 1, 2, 5, 9, 12, 15])
    return tiles


def random_payload(rng: random.Random) -> dict:
    cycles = rng.choice(
        [736, 737, 1472, 1473, 2208, 2944, 3000,
         rng.randint(1, 3000), rng.randint(1, 900), rng.randint(700, 1600)]
    )
    events = []
    used_cycles = set()

    # Random cfg writes: at most one per cycle.
    n_cfg = rng.randint(0, 14)
    for _ in range(n_cfg):
        for _try in range(20):
            c = rng.randrange(cycles)
            if c not in used_cycles:
                used_cycles.add(c)
                break
        else:
            continue
        events.append({
            "type": "cfg",
            "cycle": c,
            "slot": rng.randrange(8),
            "enable": rng.choice([True, True, False]),
            "tile": rng.randrange(16),
            "x0": rng.randint(-7, 31),
            "y0": rng.randint(-3, 15),
        })

    # Random reset pulses (sometimes multi-cycle).
    n_rst = rng.randint(0, 3)
    for _ in range(n_rst):
        c = rng.randrange(cycles)
        events.append({
            "type": "reset",
            "cycle": c,
            "duration": rng.choice([1, 1, 1, 2, 3]),
        })

    rng.shuffle(events)
    initial_reset = rng.choice([True, True, True, False])
    initial_cycles = rng.choice([1, 1, 2])
    if not initial_reset:
        # Deterministic power-up is required: supply an explicit cycle-0 reset.
        events.append({"type": "reset", "cycle": 0,
                       "duration": rng.choice([1, 2])})
    return {
        "cycles": cycles,
        "tiles": random_tiles(rng),
        "events": events,
        "initial_reset": initial_reset,
        "initial_reset_cycles": initial_cycles,
        "include_trace": False,
    }


def main() -> int:
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 20261209
    njobs = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    rng = random.Random(seed)
    stats = collect_stats()
    failures = 0
    total_frames = 0
    total_reads = 0

    for j in range(njobs):
        payload = random_payload(rng)
        try:
            res = run_simulation(payload, synth_stats=stats)
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[job {j}] EXCEPTION {exc!r}")
            continue
        total_frames += res["frame_count"]
        total_reads += res["rom_read_count"]
        if not res.get("verified"):
            failures += 1
            print(f"[job {j}] MISMATCH cycles={payload['cycles']} "
                  f"events={len(payload['events'])}")
            for m in res["verification"]["mismatches"][:8]:
                print("   ", m)
        elif (j + 1) % 10 == 0:
            print(f"[job {j + 1}/{njobs}] ok  frames={res['frame_count']} "
                  f"reads={res['rom_read_count']}")

    print(f"\nFUZZ seed={seed} jobs={njobs} failures={failures} "
          f"frames={total_frames} rom_reads={total_reads}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

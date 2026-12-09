#!/usr/bin/env python3
"""
Generate examples/request_basic.json — a self-contained API request that
exercises several slots, edge clipping, overlap priority and a mid-frame
coordinate change that only takes effect in the next frame.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def blank_tiles():
    return [[[0] * 8 for _ in range(4)] for _ in range(16)]


def setpx(t, r, k, c):
    TILES[t][r][k] = c


TILES = blank_tiles()

# tile 0: solid block colour 5
for r in range(4):
    for k in range(8):
        setpx(0, r, k, 5)

# tile 1: 8x4 outline in colour 3 (transparent interior)
for k in range(8):
    setpx(1, 0, k, 3)
    setpx(1, 3, k, 3)
for r in range(4):
    setpx(1, r, 0, 3)
    setpx(1, r, 7, 3)

# tile 2: diagonal stripes colour 7
for r in range(4):
    for k in range(8):
        if (k + r) % 3 == 0:
            setpx(2, r, k, 7)

# tile 3: left-pointing arrow colour 2
arrow = [
    [0, 0, 2, 2, 2, 0, 0, 0],
    [2, 2, 2, 2, 2, 2, 0, 0],
    [2, 2, 2, 2, 2, 2, 0, 0],
    [0, 0, 2, 2, 2, 0, 0, 0],
]
for r in range(4):
    for k in range(8):
        setpx(3, r, k, arrow[r][k])

# tile 4: checkerboard colour 1 / 9
for r in range(4):
    for k in range(8):
        setpx(4, r, k, 1 if (r + k) % 2 == 0 else 9)

# tile 5: vertical bars colour 12
for r in range(4):
    for k in range(8):
        setpx(5, r, k, 12 if k % 2 == 0 else 0)

request = {
    "cycles": 2208,  # 3 complete frames: 0..735, 736..1471, 1472..2207
    "tiles": TILES,
    "initial_reset": True,
    "include_trace": False,
    "events": [
        # ---- initial layout, written in frame 0 -> visible in frame 1 ----
        {"type": "cfg", "cycle": 1, "slot": 0, "enable": True, "tile": 0,
         "x0": 2, "y0": 1},
        {"type": "cfg", "cycle": 2, "slot": 1, "enable": True, "tile": 1,
         "x0": 10, "y0": 0},
        {"type": "cfg", "cycle": 3, "slot": 2, "enable": True, "tile": 2,
         "x0": 20, "y0": 2},
        {"type": "cfg", "cycle": 4, "slot": 3, "enable": True, "tile": 3,
         "x0": -3, "y0": -1},   # clipped at top-left
        {"type": "cfg", "cycle": 5, "slot": 4, "enable": True, "tile": 4,
         "x0": 28, "y0": 12},   # clipped at right/bottom
        {"type": "cfg", "cycle": 6, "slot": 5, "enable": True, "tile": 5,
         "x0": 14, "y0": 9},
        # ---- overlap demo: slot 0 (smallest number) wins over slot 6 -----
        {"type": "cfg", "cycle": 7, "slot": 6, "enable": True, "tile": 1,
         "x0": 8, "y0": 0},
        # ---- mid-frame move in frame 1 -> applies to frame 2 --------------
        {"type": "cfg", "cycle": 800, "slot": 0, "enable": True, "tile": 4,
         "x0": 6, "y0": 6},
    ],
}

out = ROOT / "examples" / "request_basic.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(request, indent=2))
print(f"wrote {out} ({out.stat().st_size} bytes)")

#!/usr/bin/env python3
"""
Behavioural self-test for the cursor overlay deliverable.

Every scenario runs the REAL RTL through Icarus Verilog via tools.jobrun and
compares against hand-computed expectations plus the independent reference
model cross-check embedded in the job result.

Run (with the local conda toolchain or a normal iverilog/yosys install):
    PATH=/path/to/iverilog/bin:$PATH YOSYS=/path/to/yosys \
        python3 tests/selftest.py
Set RUN_HTTP=1 to also exercise the already-running HTTP service on
CURSOR_HTTP_URL (default http://127.0.0.1:8080).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from jobrun import JobError, run_simulation  # noqa: E402
from synth_stats import collect_stats  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def solid_tile(color: int) -> list:
    return [[[color] * 8 for _ in range(4)] for _ in range(16)]


def band_tile() -> list:
    """tile 0: row r is solid colour r+1 (1..4); all other tiles zero."""
    tiles = [[[0] * 8 for _ in range(4)] for _ in range(16)]
    for r in range(4):
        for k in range(8):
            tiles[0][r][k] = r + 1
    return tiles


def run(payload: dict, stats: dict | None = None):
    return run_simulation(payload, synth_stats=stats or {"available": False})


def frame_rows(result: dict, idx: int) -> list[str]:
    return result["frames"][idx]["rows"]


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

def test_disabled_default(stats):
    print("test_disabled_default")
    res = run({"cycles": 736, "tiles": solid_tile(7)}, stats)
    check("one frame returned", res["frame_count"] == 1, res["frame_count"])
    check("frame all zero", all(r == "0" * 32 for r in frame_rows(res, 0)))
    check("no rom reads", res["rom_read_count"] == 0, res["rom_read_count"])
    check("reference matches", res["verified"], res["verification"]["mismatches"][:3])
    check("outputs length", len(res["outputs"]) == 736)
    # Timing shape: exactly 14 de=0 then 32 de=1 per line.
    de = [o["de"] for o in res["outputs"]]
    ok_shape = True
    for line in range(16):
        seg = de[line * 46:(line + 1) * 46]
        if seg != [0] * 14 + [1] * 32:
            ok_shape = False
    check("14 blank + 32 active per line", ok_shape)


def test_single_slot(stats):
    print("test_single_slot_bands")
    tiles = band_tile()
    payload = {
        "cycles": 1472,  # frame0 reset-disabled, frame1 configured
        "tiles": tiles,
        "include_trace": False,
        "events": [
            {"type": "cfg", "cycle": 1, "slot": 0, "enable": True,
             "tile": 0, "x0": 0, "y0": 0},
        ],
    }
    res = run(payload, stats)
    check("2 frames", res["frame_count"] == 2, res["frame_count"])
    check("frame0 empty", all(r == "0" * 32 for r in frame_rows(res, 0)))
    exp = [
        "11111111" + "0" * 24,
        "22222222" + "0" * 24,
        "33333333" + "0" * 24,
        "44444444" + "0" * 24,
        "0" * 32, "0" * 32, "0" * 32, "0" * 32,
        "0" * 32, "0" * 32, "0" * 32, "0" * 32,
        "0" * 32, "0" * 32, "0" * 32, "0" * 32,
    ]
    check("frame1 exact band image", frame_rows(res, 1) == exp,
          "\n got:\n" + "\n".join(frame_rows(res, 1)))
    check("4 rom reads (4 rows)", res["rom_read_count"] == 4,
          res["rom_read_count"])
    check("rom addrs 0..3 paired data",
          [(r["addr"], r["data"]) for r in res["rom_reads"]] ==
          [(0, "11111111"), (1, "22222222"), (2, "33333333"), (3, "44444444")],
          res["rom_reads"])
    check("reference matches", res["verified"], res["verification"]["mismatches"][:3])


def test_priority_and_transparency(stats):
    print("test_priority_and_transparency")
    tiles = [[[0] * 8 for _ in range(4)] for _ in range(16)]
    # slot0 tile0: only column k=0 is colour 1 (a vertical line at its left)
    for r in range(4):
        tiles[0][r][0] = 1
    # slot1 tile1: solid colour 9
    for r in range(4):
        for k in range(8):
            tiles[1][r][k] = 9
    payload = {
        "cycles": 1472, "tiles": tiles, "include_trace": False,
        "events": [
            {"type": "cfg", "cycle": 1, "slot": 0, "enable": True,
             "tile": 0, "x0": 0, "y0": 0},
            {"type": "cfg", "cycle": 2, "slot": 1, "enable": True,
             "tile": 1, "x0": 0, "y0": 0},
        ],
    }
    res = run(payload, stats)
    rows = frame_rows(res, 1)
    # At x=0 slot0 nonzero -> colour 1 wins (smallest slot).
    check("slot0 nonzero wins at x0", all(rows[y][0] == "1" for y in range(4)),
          [rows[y][:8] for y in range(4)])
    # At x=1..7 slot0 pixel is transparent(0) -> slot1 colour 9 shows.
    check("transparent slot0 lets slot1 through",
          all(rows[y][1:8] == "9" * 7 for y in range(4)),
          [rows[y][:8] for y in range(4)])
    check("reference matches", res["verified"], res["verification"]["mismatches"][:3])


def clip_pattern_tile(tile_id: int) -> list:
    """Each clip slot gets its own tile with a formula pattern (never 0)."""
    tiles = [[[0] * 8 for _ in range(4)] for _ in range(16)]
    for r in range(4):
        for k in range(8):
            tiles[tile_id][r][k] = (tile_id * 17 + r * 8 + k) % 15 + 1
    return tiles


def test_edge_clipping(stats):
    print("test_edge_clipping_ranges")
    tiles = [[[0] * 8 for _ in range(4)] for _ in range(16)]
    for tid in range(4):
        pat = clip_pattern_tile(tid)
        tiles[tid] = pat[tid]
    events = [
        # slot0 tile0 at (-7,0): only tile col k=7 reaches screen x=0 (y0..3)
        {"type": "cfg", "cycle": 1, "slot": 0, "enable": True,
         "tile": 0, "x0": -7, "y0": 0},
        # slot1 tile1 at (31,0): only k=0 reaches screen x=31 (y0..3)
        {"type": "cfg", "cycle": 2, "slot": 1, "enable": True,
         "tile": 1, "x0": 31, "y0": 0},
        # slot2 tile2 at (8,-3): only r=3 reaches screen y=0, x=8..15
        {"type": "cfg", "cycle": 3, "slot": 2, "enable": True,
         "tile": 2, "x0": 8, "y0": -3},
        # slot3 tile3 at (0,15): only r=0 reaches screen y=15, x=0..7
        {"type": "cfg", "cycle": 4, "slot": 3, "enable": True,
         "tile": 3, "x0": 0, "y0": 15},
    ]
    res = run({"cycles": 1472, "tiles": tiles, "include_trace": False,
               "events": events}, stats)
    rows = frame_rows(res, 1)

    def hv(tid, r, k):
        return format((tid * 17 + r * 8 + k) % 15 + 1, "x")

    # slot0 at (-7,0): screen (y, x=0) -> tile0 (r=y, k=7).
    exp_left = [hv(0, y, 7) for y in range(4)]
    got_left = [rows[y][0] for y in range(4)]
    check("x0=-7 left edge column", got_left == exp_left,
          f"got={got_left} exp={exp_left}")
    # slot1 at (31,0): screen x=31 -> tile1 (r=y, k=0).
    exp_right = [hv(1, y, 0) for y in range(4)]
    got_right = [rows[y][31] for y in range(4)]
    check("x0=31 right edge column", got_right == exp_right,
          f"got={got_right} exp={exp_right}")
    # slot2 at (8,-3): screen y=0 -> tile2 r=3; screen x=8+k.
    exp_top = "".join(hv(2, 3, k) for k in range(8))
    got_top = rows[0][8:16]
    check("y0=-3 top edge row segment", got_top == exp_top,
          f"got={got_top} exp={exp_top}")
    # slot3 at (0,15): screen y=15 -> tile3 r=0; x=k.
    exp_bottom = "".join(hv(3, 0, k) for k in range(8))
    got_bottom = rows[15][0:8]
    check("y0=15 bottom edge row", got_bottom == exp_bottom,
          f"got={got_bottom} exp={exp_bottom}")
    check("reference matches", res["verified"], res["verification"]["mismatches"][:3])


def test_latch_boundary(stats):
    print("test_frame_latch_boundary")
    tiles = band_tile()
    # Write at cycle 735 (last beat of frame0, beat45/line15 is cycle 735? no:
    # cycle 735 = line15 beat45 indeed) -> present in live before the wrap
    # edge E736 -> latched into frame1.
    # Write at cycle 736 (first beat of frame1 = latch beat) -> excluded from
    # frame1, appears in frame2.
    payload = {
        "cycles": 2208, "tiles": tiles, "include_trace": False,
        "events": [
            {"type": "cfg", "cycle": 735, "slot": 0, "enable": True,
             "tile": 0, "x0": 0, "y0": 0},
            {"type": "cfg", "cycle": 736, "slot": 1, "enable": True,
             "tile": 0, "x0": 12, "y0": 0},
        ],
    }
    res = run(payload, stats)
    check("3 frames", res["frame_count"] == 3, res["frame_count"])
    f0, f1, f2 = frame_rows(res, 0), frame_rows(res, 1), frame_rows(res, 2)
    check("frame0 empty", all(r == "0" * 32 for r in f0))
    # frame1: only slot0 (written c735) at x0..7 bands; slot1 absent.
    check("c735 write latched into frame1",
          f1[0][:8] == "11111111" and f1[0][8:12] == "0000", f1[0])
    check("c736 write excluded from frame1",
          all(f1[y][12:20] == "00000000" for y in range(4)),
          [f1[y][10:22] for y in range(4)])
    # frame2: slot0 still configured (live retained) AND slot1 at x12..19.
    check("c736 write appears in frame2",
          all(f2[y][12:20] == str(y + 1) * 8 for y in range(4)),
          [f2[y][10:22] for y in range(4)])
    check("reference matches", res["verified"], res["verification"]["mismatches"][:3])


def test_midframe_change(stats):
    print("test_midframe_change")
    tA = solid_tile(3)
    tB = solid_tile(8)
    tiles = tA
    for r in range(4):
        for k in range(8):
            tiles[1][r][k] = 8
    payload = {
        "cycles": 2208, "tiles": tiles, "include_trace": False,
        "events": [
            {"type": "cfg", "cycle": 1, "slot": 0, "enable": True,
             "tile": 0, "x0": 0, "y0": 0},   # colour 3 in frame1
            {"type": "cfg", "cycle": 800, "slot": 0, "enable": True,
             "tile": 1, "x0": 0, "y0": 0},   # frame1 change -> frame2 colour 8
        ],
    }
    res = run(payload, stats)
    f1, f2 = frame_rows(res, 1), frame_rows(res, 2)
    check("frame1 shows tile A colour3", all(f1[y][:8] == "3" * 8 for y in range(4)))
    check("frame2 shows tile B colour8", all(f2[y][:8] == "8" * 8 for y in range(4)))
    check("reference matches", res["verified"], res["verification"]["mismatches"][:3])


def test_midrun_reset(stats):
    print("test_midrun_reset")
    tiles = band_tile()
    payload = {
        "cycles": 2000, "tiles": tiles, "include_trace": False,
        "events": [
            {"type": "cfg", "cycle": 2, "slot": 0, "enable": True,
             "tile": 0, "x0": 0, "y0": 0},
            {"type": "reset", "cycle": 100, "duration": 1},
            {"type": "cfg", "cycle": 110, "slot": 0, "enable": True,
             "tile": 0, "x0": 0, "y0": 0},
            {"type": "reset", "cycle": 1600, "duration": 2},
        ],
    }
    res = run(payload, stats)
    check("2 complete frames after reset segments", res["frame_count"] == 2,
          res["frame_count"])
    f0, f1 = frame_rows(res, 0), frame_rows(res, 1)
    # First completed frame is the reset segment starting c100: reset cleared
    # config -> all zero.
    check("post-reset frame is disabled/empty",
          all(r == "0" * 32 for r in f0), f0[0])
    # Next frame (latched at c836 wrap) includes the c110 write -> bands.
    check("config after reset appears in following frame",
          f1[0][:8] == "11111111" and f1[3][:8] == "44444444", f1[:4])
    # Trace must show the reset beat restarting coordinates at cycle 100.
    o100 = res["outputs"][100]
    check("reset cycle restarts beat0/line0/frame0",
          o100["rst"] == 1 and o100["beat"] == 0 and o100["line"] == 0 and
          o100["frame"] == 0, o100)
    o1600 = res["outputs"][1600]
    check("second reset (duration2) sampled at 1600", o1600["rst"] == 1)
    check("reference matches", res["verified"], res["verification"]["mismatches"][:3])


def test_max_cycles(stats):
    print("test_max_cycles_3000")
    res = run({
        "cycles": 3000, "tiles": band_tile(), "include_trace": False,
        "events": [{"type": "cfg", "cycle": 1, "slot": 0, "enable": True,
                    "tile": 0, "x0": 0, "y0": 0}],
    }, stats)
    check("3000 outputs", len(res["outputs"]) == 3000)
    # Completions at 735, 1471, 2207, 2943 -> 4 complete frames.
    check("4 complete frames", res["frame_count"] == 4, res["frame_count"])
    check("last frame (seq3) configured",
          frame_rows(res, 3)[0][:8] == "11111111")
    check("reference matches", res["verified"], res["verification"]["mismatches"][:5])


def test_input_encodings(stats):
    print("test_input_encodings")
    canonical = band_tile()
    base_events = [{"type": "cfg", "cycle": 1, "slot": 0, "enable": True,
                    "tile": 0, "x0": 0, "y0": 0}]
    base = run({"cycles": 1472, "tiles": canonical, "include_trace": False,
                "events": base_events}, stats)
    expected_row = frame_rows(base, 1)

    # 64 rows x 8 nibbles (tile-major flatten)
    rows64 = [canonical[t][r] for t in range(16) for r in range(4)]
    r1 = run({"cycles": 1472, "tiles": rows64, "include_trace": False,
              "events": base_events}, stats)
    check("64-row encoding matches", frame_rows(r1, 1) == expected_row)

    # flat 2048 nibbles
    flat = [v for t in canonical for r in range(4) for v in t[r]]
    r2 = run({"cycles": 1472, "tiles": flat, "include_trace": False,
              "events": base_events}, stats)
    check("flat nibble encoding matches", frame_rows(r2, 1) == expected_row)

    # 64 packed hex words (ROM file encoding)
    words = [f"{sum(canonical[t][r][k] << (4*k) for k in range(8)):08x}"
             for t in range(16) for r in range(4)]
    r3 = run({"cycles": 1472, "tiles": words, "include_trace": False,
              "events": base_events}, stats)
    check("packed-hex-word encoding matches", frame_rows(r3, 1) == expected_row)

    # compact array events
    r4 = run({"cycles": 1472, "tiles": canonical, "include_trace": False,
              "events": [[1, "cfg", 0, True, 0, 0, 0]]}, stats)
    check("compact event array", frame_rows(r4, 1) == expected_row)
    check("reference matches all",
          all(r["verified"] for r in (base, r1, r2, r3, r4)))


def test_validation():
    print("test_validation_errors")
    good_tiles = band_tile()
    bad = []
    try:
        run({"cycles": 3001, "tiles": good_tiles}); bad.append("cycles>3000")
    except JobError as e:
        check("cycles cap 3000 -> 400", e.status == 400 and "3000" in e.message)
    try:
        run({"cycles": 100, "tiles": good_tiles,
             "events": [{"type": "cfg", "cycle": 1, "slot": 8, "enable": True,
                         "tile": 0, "x0": 0, "y0": 0}]}); bad.append("slot8")
    except JobError as e:
        check("slot 0..7 enforced", e.status == 400)
    try:
        run({"cycles": 100, "tiles": good_tiles,
             "events": [{"type": "cfg", "cycle": 1, "slot": 0, "enable": True,
                         "tile": 16, "x0": 0, "y0": 0}]}); bad.append("tile16")
    except JobError as e:
        check("tile 0..15 enforced", e.status == 400)
    for x, y in [(-8, 0), (32, 0), (0, -4), (0, 16)]:
        try:
            run({"cycles": 100, "tiles": good_tiles,
                 "events": [{"type": "cfg", "cycle": 1, "slot": 0,
                             "enable": True, "tile": 0, "x0": x, "y0": y}]})
            bad.append(f"range {x},{y}")
        except JobError as e:
            check(f"coord range x={x} y={y} rejected", e.status == 400)
    try:
        run({"cycles": 100, "tiles": good_tiles,
             "events": [
                 {"type": "cfg", "cycle": 5, "slot": 0, "enable": True,
                  "tile": 0, "x0": 0, "y0": 0},
                 {"type": "cfg", "cycle": 5, "slot": 1, "enable": True,
                  "tile": 0, "x0": 0, "y0": 0},
             ]}); bad.append("dup cycle")
    except JobError as e:
        check("one cfg per beat enforced", e.status == 400 and "at most one" in e.message)
    try:
        run({"cycles": 100, "tiles": [[0] * 8 for _ in range(16)]}); bad.append("bad tiles")
    except JobError as e:
        check("malformed tiles rejected", e.status == 400)
    check("no unexpected validation failures", not bad, str(bad))


def test_synthesis(stats):
    print("test_synthesis_constraints")
    check("yosys available", stats.get("available") is True, stats.get("message"))
    check("zero latches", stats.get("latch_count") == 0, stats.get("latch_count"))
    check("ff bits <= 700", (stats.get("ff_bits") or 9999) <= 700,
          stats.get("ff_bits"))
    check("ff bits == 529 (rtl accounting)", stats.get("ff_bits") == 529,
          stats.get("ff_bits"))


def test_http():
    url = os.environ.get("CURSOR_HTTP_URL", "http://127.0.0.1:8080")
    print(f"test_http_against {url}")
    try:
        with urllib.request.urlopen(url + "/health", timeout=5) as r:
            health = json.loads(r.read())
        check("health ok", health["status"] == "ok")
        payload = {
            "cycles": 1472, "tiles": band_tile(), "include_trace": False,
            "events": [{"type": "cfg", "cycle": 1, "slot": 0,
                         "enable": True, "tile": 0, "x0": 0, "y0": 0}],
        }
        req = urllib.request.Request(
            url + "/api/simulate", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read())
        check("http job verified", res.get("verified") is True,
              res.get("verification", {}).get("mismatches"))
        check("http frame image", frame_rows(res, 1)[0][:8] == "11111111")
    except Exception as exc:  # noqa: BLE001
        check("http service reachable", False, repr(exc))


def main() -> int:
    stats = collect_stats()
    cases = [
        ("synthesis", lambda: test_synthesis(stats)),
        ("disabled_default", lambda: test_disabled_default(stats)),
        ("single_slot", lambda: test_single_slot(stats)),
        ("priority_transparency", lambda: test_priority_and_transparency(stats)),
        ("edge_clipping", lambda: test_edge_clipping(stats)),
        ("latch_boundary", lambda: test_latch_boundary(stats)),
        ("midframe_change", lambda: test_midframe_change(stats)),
        ("midrun_reset", lambda: test_midrun_reset(stats)),
        ("max_cycles", lambda: test_max_cycles(stats)),
        ("input_encodings", lambda: test_input_encodings(stats)),
        ("validation", test_validation),
    ]
    if os.environ.get("RUN_HTTP") == "1":
        cases.append(("http", test_http))

    for name, fn in cases:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            global FAIL
            FAIL += 1
            print(f"  ERROR in {name}: {exc!r}")
            traceback.print_exc()

    print(f"\n==== {PASS} passed, {FAIL} failed ====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

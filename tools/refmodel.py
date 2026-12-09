#!/usr/bin/env python3
"""
Independent cycle-accurate functional reference for cursor_overlay.

This is a software model of the *specified* scanline behaviour (timing,
double-buffered frame configuration, signed edge clipping, ROM row schedule
and smallest-slot-wins priority).  It is used by the simulation service to
cross-check the logs produced by the actual Verilog RTL simulation; it is
never the source of the returned frame images (those are parsed from the
RTL testbench output).

Cycle convention (must match tb/cursor_tb.v):
  * Cycle n is the n-th clock pulse; inputs vector n is sampled at the
    rising edge of cycle n and the logged outputs are the DUT state after
    that edge.
  * rst[n] == 1 puts the DUT in synchronous reset at edge n (config banks
    and counters cleared; post-edge state is line 0 / beat 0).
  * Otherwise a cfg vector at cycle n updates the LIVE bank at edge n.
  * At the wrap edge (old beat 45, old line 15) the FRAME bank is latched
    from the LIVE bank as it was *before* that edge, so a cfg write on the
    latch cycle itself reaches live only and applies next frame.
  * Beat b (0..45) maps to the blank/active schedule; the ROM issue slot
    map is beat 1..8 -> slot 0..7.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

MAX_CYCLES = 3000
WIDTH = 32
HEIGHT = 16
TILE_W = 8
TILE_H = 4
NTILES = 16
NSLOTS = 8
BLANK = 14
ACTIVE = 32
LINE_BEATS = BLANK + ACTIVE  # 46
FRAME_BEATS = LINE_BEATS * HEIGHT  # 736


@dataclass
class SlotCfg:
    en: bool = False
    tile: int = 0
    x0: int = 0
    y0: int = 0

    def copy(self) -> "SlotCfg":
        return SlotCfg(self.en, self.tile, self.x0, self.y0)


@dataclass
class CfgEvent:
    slot: int
    en: bool
    tile: int
    x0: int
    y0: int


def decode_tiles(raw: Any) -> List[List[List[int]]]:
    """
    Normalise the request tile table into tiles[t][r][k], t in 0..15,
    r in 0..3, k in 0..7 (left-to-right), values 0..15.

    Accepted forms:
      * 16 tiles x 4 rows x 8 ints                      (canonical)
      * 64 rows x 8 ints (tile-major flatten)
      * flat list of 2048 nibbles (tile*32 + row*8 + k)
      * 16 tiles x 4 rows of 8-char hex strings
      * 64 hex words (8 hex chars) packed with nibble k at bits [4k+:4]
        (i.e. the exact tiles.hex encoding used by the ROM)
    """
    if raw is None:
        raise ValueError("tiles/tile_table is required")

    # Form: list of 64 packed hex words.
    if isinstance(raw, list) and len(raw) == 64 and all(
        isinstance(v, str) for v in raw
    ):
        tiles = [[[0] * TILE_W for _ in range(TILE_H)] for _ in range(NTILES)]
        for idx, word in enumerate(raw):
            w = int(word, 16)
            t, r = divmod(idx, TILE_H)
            for k in range(TILE_W):
                tiles[t][r][k] = (w >> (4 * k)) & 0xF
        return tiles

    # Form: flat list of 2048 nibbles.
    if isinstance(raw, list) and len(raw) == NTILES * TILE_H * TILE_W and all(
        isinstance(v, int) and not isinstance(v, bool) for v in raw
    ):
        tiles = [[[0] * TILE_W for _ in range(TILE_W)] for _ in range(NTILES)]
        for i, v in enumerate(raw):
            if not 0 <= v <= 15:
                raise ValueError(f"tile nibble out of range 0..15 at index {i}")
            t, rem = divmod(i, TILE_H * TILE_W)
            r, k = divmod(rem, TILE_W)
            tiles[t][r][k] = v
        return tiles

    # Form: 64 rows x 8 nibbles, tile-major flatten (tile t occupies rows
    # t*4 .. t*4+3).
    if (
        isinstance(raw, list)
        and len(raw) == NTILES * TILE_H
        and all(isinstance(row, list) and len(row) == TILE_W for row in raw)
    ):
        tiles = [[[0] * TILE_W for _ in range(TILE_H)] for _ in range(NTILES)]
        for idx, row in enumerate(raw):
            t, r = divmod(idx, TILE_H)
            for k, v in enumerate(row):
                v = int(v)
                if not 0 <= v <= 15:
                    raise ValueError(f"tile row {idx} pixel {k}={v} out of 0..15")
                tiles[t][r][k] = v
        return tiles

    if not isinstance(raw, list) or len(raw) != NTILES:
        raise ValueError("tile table must contain 16 tiles")

    tiles = [[[0] * TILE_W for _ in range(TILE_W)] for _ in range(NTILES)]
    for t, tile in enumerate(raw):
        if isinstance(tile, list) and len(tile) == TILE_H and all(
            isinstance(row, list) and len(row) == TILE_W for row in tile
        ):
            for r, row in enumerate(tile):
                for k, v in enumerate(row):
                    v = int(v)
                    if not 0 <= v <= 15:
                        raise ValueError(f"tiles[{t}][{r}][{k}]={v} out of 0..15")
                    tiles[t][r][k] = v
        elif isinstance(tile, list) and len(tile) == TILE_H and all(
            isinstance(row, str) for row in tile
        ):
            for r, s in enumerate(tile):
                if len(s) != TILE_W:
                    raise ValueError(f"tiles[{t}][{r}] hex row must be 8 chars")
                for k, ch in enumerate(s):
                    tiles[t][r][k] = int(ch, 16)
        else:
            raise ValueError(
                f"tiles[{t}] must be 4 rows of 8 nibbles/ints or 4 hex strings"
            )
    return tiles


def validate_cfg_event(ev: Dict[str, Any], cycle: int) -> CfgEvent:
    slot = int(ev["slot"])
    if not 0 <= slot < NSLOTS:
        raise ValueError(f"cfg event at cycle {cycle}: slot {slot} out of 0..7")
    en = ev.get("enable", ev.get("en", False))
    if isinstance(en, str):
        en = en.lower() in ("1", "true", "yes", "on")
    en = bool(en)
    tile = int(ev["tile"])
    if not 0 <= tile < NTILES:
        raise ValueError(f"cfg event at cycle {cycle}: tile {tile} out of 0..15")
    x0 = int(ev["x0"])
    y0 = int(ev["y0"])
    if not -7 <= x0 <= 31:
        raise ValueError(f"cfg event at cycle {cycle}: x0={x0} out of -7..31")
    if not -3 <= y0 <= 15:
        raise ValueError(f"cfg event at cycle {cycle}: y0={y0} out of -3..15")
    return CfgEvent(slot=slot, en=en, tile=tile, x0=x0, y0=y0)


def pack_cfg_word(ev: Optional[CfgEvent]) -> int:
    if ev is None:
        return 0
    return (
        (1 << 23)
        | ((ev.slot & 0x7) << 20)
        | ((1 if ev.en else 0) << 19)
        | ((ev.tile & 0xF) << 15)
        | ((ev.x0 & 0x3F) << 9)
        | ((ev.y0 & 0x1F) << 4)
    )


def pack_row_word(row: List[int]) -> int:
    return sum((int(v) & 0xF) << (4 * k) for k, v in enumerate(row))


def simulate(
    tiles: List[List[List[int]]],
    rst_vec: List[int],
    cfg_vec: List[Optional[CfgEvent]],
    cycles: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return (per-cycle expected outputs, expected ROM issue records)."""
    live = [SlotCfg() for _ in range(NSLOTS)]
    frame = [SlotCfg() for _ in range(NSLOTS)]
    beat = 0
    line = 0
    frame_cnt = 0

    outputs: List[Dict[str, Any]] = []
    rom_issues: List[Dict[str, Any]] = []

    for n in range(cycles):
        rst = bool(rst_vec[n]) if n < len(rst_vec) else False
        cev = cfg_vec[n] if n < len(cfg_vec) else None

        if rst:
            live = [SlotCfg() for _ in range(NSLOTS)]
            frame = [SlotCfg() for _ in range(NSLOTS)]
            beat = 0
            line = 0
            frame_cnt = 0
        else:
            # Master write lands in the LIVE bank at this edge.
            new_live = [s.copy() for s in live]
            if cev is not None:
                new_live[cev.slot] = SlotCfg(cev.en, cev.tile, cev.x0, cev.y0)

            old_beat, old_line = beat, line
            if old_beat == LINE_BEATS - 1:
                beat = 0
                if old_line == HEIGHT - 1:
                    line = 0
                    frame_cnt = (frame_cnt + 1) & 0x7
                    # Latch the OLD live bank (pre-edge write).
                    frame = [s.copy() for s in live]
                else:
                    line = old_line + 1
            else:
                beat = old_beat + 1

            live = new_live

        de = beat >= BLANK
        x = beat - BLANK if de else 0

        # ROM issue scheduled from the post-edge beat/frame state.
        if 1 <= beat <= 8:
            s = beat - 1
            sl = frame[s]
            dy = line - sl.y0
            if sl.en and 0 <= dy < TILE_H:
                r = dy
                addr = (sl.tile << 2) | r
                rom_issues.append(
                    {
                        "cycle": n,
                        "slot": s,
                        "tile": sl.tile,
                        "row": r,
                        "addr": addr,
                        "data": pack_row_word(tiles[sl.tile][r]),
                    }
                )

        # Pixel: smallest slot index with a non-zero covering nibble wins.
        pix = 0
        if de:
            for s in range(NSLOTS):
                sl = frame[s]
                dy = line - sl.y0
                dx = x - sl.x0
                if sl.en and 0 <= dy < TILE_H and 0 <= dx < TILE_W:
                    c = tiles[sl.tile][dy][dx]
                    if c != 0:
                        pix = c
                        break

        outputs.append(
            {
                "cycle": n,
                "rst": 1 if rst else 0,
                "de": 1 if de else 0,
                "pixel": pix,
                "line": line,
                "beat": beat,
                "frame": frame_cnt,
            }
        )

    return outputs, rom_issues


def frames_from_outputs(outputs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Assemble complete 16x32 frames purely from de=1 cycle records."""
    frames: List[Dict[str, Any]] = []
    cur: Dict[int, List[int]] = {}
    seq = -1
    for o in outputs:
        if o["de"]:
            x = o["beat"] - BLANK
            cur.setdefault(o["line"], [0] * WIDTH)[x] = o["pixel"]
            if o["line"] == HEIGHT - 1 and o["beat"] == LINE_BEATS - 1:
                seq += 1
                rows = ["".join(f"{cur[y][x]:x}" for x in range(WIDTH)) for y in range(HEIGHT)]
                frames.append({"seq": seq, "frame": o["frame"], "rows": rows})
                cur = {}
    return frames

#!/usr/bin/env python3
"""
Cursor overlay verification HTTP service.

Stdlib-only HTTP server that exposes the RTL simulation API:

  GET  /                -> API description / schema summary
  GET  /health          -> liveness + tool availability
  GET  /api/stats       -> cached Yosys latch / flip-flop statistics
  POST /api/simulate    -> run one job (also /api/v1/simulate, /simulate)

The service runs the real Icarus Verilog simulation of the synthesizable
RTL for every request and returns the completed frame pictures, the
per-cycle output stream, the paired ROM read records and the synthesis
statistics.  It is started by `docker compose up --build` (see
docker-compose.yml) or directly:

    python3 tools/serve.py --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))

from jobrun import JobError, run_simulation  # noqa: E402
from synth_stats import collect_stats  # noqa: E402

HOST = os.environ.get("CURSOR_HOST", "0.0.0.0")
PORT = int(os.environ.get("CURSOR_PORT", os.environ.get("PORT", "8080")))
ALT_PORT = int(os.environ.get("CURSOR_ALT_PORT", "8000"))
MAX_BODY_BYTES = 16 * 1024 * 1024

STATS_LOCK = threading.Lock()
STATS_CACHE: Dict[str, Any] = {"data": None}


def get_stats() -> Dict[str, Any]:
    with STATS_LOCK:
        if STATS_CACHE["data"] is None:
            STATS_CACHE["data"] = collect_stats()
        return STATS_CACHE["data"]


API_DOC = {
    "service": "cursor-overlay-verification",
    "version": "1.0",
    "description": (
        "Single-clock synchronous-reset Verilog scanline overlay for 8 "
        "cursor slots over 16x32 canvas, 8x4 4-bit tiles in a single-port "
        "synchronous ROM. Every request is simulated with the real RTL "
        "(Icarus Verilog)."
    ),
    "endpoints": {
        "GET /": "this description",
        "GET /health": "health and tool status",
        "GET /api/stats": "Yosys latch count / flip-flop bits",
        "POST /api/simulate": "run a simulation job",
    },
    "request_schema": {
        "cycles": "int 1..3000 (default 736 = one 16-line frame)",
        "tiles": (
            "16 tiles x 4 rows x 8 nibbles (0..15), row-major "
            "tiles[t][r][k] with k left-to-right; also accepts 64 rows x 8 "
            "nibbles, a flat 2048-nibble list, hex-string rows, or 64 "
            "packed 8-hex-word ROM rows"
        ),
        "events": (
            "optional unified list of {type:'cfg', cycle, slot:0..7, "
            "enable:bool, tile:0..15, x0:-7..31, y0:-3..15} and "
            "{type:'reset', cycle, duration?:1..100}; at most one cfg "
            "event per cycle"
        ),
        "config_events": "shortcut list of cfg events",
        "reset_events": "shortcut list of reset events",
        "initial_reset": "bool, force synchronous reset at cycle 0 (default true)",
        "initial_reset_cycles": "int 0..16 (default 1)",
        "include_trace": "bool, include raw per-cycle bus trace (default true)",
    },
    "timing": {
        "cycle_0": "initial synchronous reset beat = line 0 / blank beat 0",
        "line_beats": "14 blank (de=0) + 32 active (de=1, x=beat-14) = 46",
        "frame_beats": "16 lines * 46 = 736",
        "frame_latch": "at the line15/beat45 -> line0/beat0 wrap the frame "
                       "config latches the live config as of the previous beat",
        "rom": "address {tile[3:0],row[1:0]}, one row read per beat max, "
               "data returned next beat",
        "priority": "non-zero nibble, smallest slot number wins, else 0",
    },
    "response_keys": [
        "ok", "verified", "cycles", "timing", "frame_count", "frames",
        "outputs", "rom_read_count", "rom_reads", "verification",
        "synthesis", "warnings", "trace",
    ],
}

_example_path = Path(__file__).resolve().parent.parent.joinpath(
    "examples", "request_basic.json"
)
if _example_path.exists():
    try:
        API_DOC["example_request"] = json.loads(_example_path.read_text())
    except json.JSONDecodeError:
        API_DOC["example_request"] = _example_path.read_text()
else:
    API_DOC["example_request"] = None


class Handler(BaseHTTPRequestHandler):
    server_version = "CursorSim/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet-ish logs
        sys.stderr.write("[serve] %s - %s\n" % (self.address_string(), fmt % args))

    def _send_json(self, status: int, obj: Dict[str, Any]) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_json(204, {})

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index", "/api", "/api/"):
            self._send_json(200, API_DOC)
        elif path == "/health":
            stats = get_stats()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "cursor-overlay-verification",
                    "synthesis_available": bool(stats.get("available")),
                    "latch_count": stats.get("latch_count"),
                    "ff_bits": stats.get("ff_bits"),
                    "ff_budget": stats.get("ff_budget"),
                },
            )
        elif path in ("/api/stats", "/stats"):
            self._send_json(200, get_stats())
        else:
            self._send_json(404, {"ok": False, "error": f"unknown path {path}"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path not in (
            "/api/simulate", "/api/v1/simulate", "/simulate", "/api/sim",
            "/run", "/api/run", "/api/v1/run",
        ):
            self._send_json(404, {"ok": False, "error": f"unknown path {path}"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            self._send_json(400, {"ok": False, "error": "empty request body"})
            return
        if length > MAX_BODY_BYTES:
            self._send_json(413, {"ok": False, "error": "request body too large"})
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {"ok": False, "error": f"invalid JSON: {exc}"})
            return

        # Tolerate common envelope wrappers: {"request": {...}}, {"payload": ...}.
        if isinstance(payload, dict) and not any(
            k in payload for k in ("tiles", "tile_table", "cycles", "events")
        ):
            for wrap in ("request", "payload", "job", "body", "data"):
                inner = payload.get(wrap)
                if isinstance(inner, dict) and any(
                    k in inner for k in ("tiles", "tile_table", "cycles", "events")
                ):
                    payload = inner
                    break

        try:
            result = run_simulation(payload, synth_stats=get_stats())
        except JobError as exc:
            self._send_json(
                exc.status,
                {"ok": False, "error": exc.message, "details": exc.details},
            )
            return
        except Exception as exc:  # pragma: no cover - defensive
            traceback.print_exc()
            self._send_json(
                500,
                {"ok": False, "error": f"internal error: {exc}",
                 "traceback": traceback.format_exc()[-2000:]},
            )
            return
        self._send_json(200, result)


def _serve_on(port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((HOST, port), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    sys.stderr.write(f"[serve] cursor overlay API listening on http://{HOST}:{port}\n")
    return httpd


def main() -> None:
    # Pre-warm synthesis stats so the first job does not pay the yosys cost.
    threading.Thread(target=get_stats, daemon=True).start()
    servers = [_serve_on(PORT)]
    if ALT_PORT != PORT:
        try:
            servers.append(_serve_on(ALT_PORT))
        except OSError as exc:
            sys.stderr.write(f"[serve] alt port {ALT_PORT} unavailable: {exc}\n")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        for httpd in servers:
            httpd.server_close()


if __name__ == "__main__":
    main()

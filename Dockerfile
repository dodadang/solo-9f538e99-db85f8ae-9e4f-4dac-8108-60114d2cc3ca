# Cursor overlay verification service.
# Provides Icarus Verilog (real RTL simulation) + Yosys (latch/FF stats) and
# the stdlib-only Python HTTP API.
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    CURSOR_HOST=0.0.0.0 \
    CURSOR_PORT=8080 \
    CURSOR_ALT_PORT=8000 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        iverilog \
        yosys \
        python3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# RTL + testbench + service code.
COPY rtl/   /app/rtl/
COPY tb/    /app/tb/
COPY tools/ /app/tools/
COPY tests/ /app/tests/
COPY examples/ /app/examples/

# Compile the actual RTL + testbench into the simulation executable.
RUN mkdir -p /app/sim \
    && iverilog -g2012 -o /app/sim/cursor_sim.vvp \
        /app/rtl/cursor_overlay.v \
        /app/rtl/tile_rom.v \
        /app/rtl/cursor_system.v \
        /app/tb/cursor_tb.v

# Sanity-check the toolchain and synthesis stats at build time.
RUN yosys -p "read_verilog /app/rtl/cursor_overlay.v; synth -top cursor_overlay" >/dev/null \
    && python3 /app/tools/synth_stats.py >/dev/null \
    && echo "image checks passed"

EXPOSE 8080 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=6 \
    CMD python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3).status==200 else 1)"

CMD ["python3", "/app/tools/serve.py"]

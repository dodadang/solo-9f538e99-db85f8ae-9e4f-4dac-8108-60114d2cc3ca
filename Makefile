# Cursor overlay verification project — common tasks.
# Requires iverilog (vvp/iverilog) and yosys on PATH for local targets;
# `docker-*` targets only require Docker + Docker Compose.

PY ?= python3
export PYTHONPATH := $(CURDIR)/tools$(if $(PYTHONPATH),:$(PYTHONPATH))

.PHONY: all build sim serve example test fuzz docker-build docker-up docker-down docker-test clean

all: build

build sim:
	bash tools/build_sim.sh

example:
	$(PY) tools/make_examples.py

serve: build
	$(PY) tools/serve.py

test:
	$(PY) tests/selftest.py

fuzz:
	$(PY) tests/fuzz.py 20261209 80

docker-build:
	docker compose build

docker-up:
	docker compose up --build

docker-down:
	docker compose down

docker-test:
	docker compose run --rm cursor-sim python3 tests/selftest.py

clean:
	rm -f sim/cursor_sim.vvp
	find . -type d -name __pycache__ -prune -exec rm -rf {} +

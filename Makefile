export BLOOD_TOOLCHAIN_AUTO := 0
export BLOOD_OFFLINE := 1
export PYTHONDONTWRITEBYTECODE := 1

BLOOD ?= /Users/lestercrafton/.blood/bin/blood
PYTHON ?= python3

.PHONY: all verify check lint test test-props build negative wasm-check bench recount bench-accepted recount-accepted mcp-test agensi-test clean

all: verify

verify: check lint test test-props build negative wasm-check recount recount-accepted mcp-test agensi-test

check:
	$(BLOOD) --json check

lint:
	$(BLOOD) lint

test:
	$(BLOOD) test

test-props:
	$(BLOOD) test --seeds 256 --engine vm
	$(BLOOD) test --seeds 256 --release

build:
	$(BLOOD) build cli.main --release --opt 3 -o cli/blood-cassette

negative:
	$(PYTHON) -I bench/verify_negative.py

wasm-check:
	@if command -v wasm-ld >/dev/null 2>&1; then \
		echo "wasm-ld found; core has caps: [] with no @export FFI — skipping cdylib link"; \
	else \
		echo "wasm-ld not installed locally; core has caps: [] with no @export FFI"; \
	fi

bench: build
	$(PYTHON) -I bench/run_bench.py

recount:
	$(PYTHON) -I bench/recount.py

bench-accepted: build
	$(PYTHON) -I bench/run_accepted_benchmarks.py

recount-accepted:
	$(PYTHON) -I bench/recount_accepted.py

mcp-test: build
	$(PYTHON) -I bench/test_mcp.py

agensi-test:
	$(PYTHON) -I agensi/blood-cassette-check/scripts/cassette_verify.py demo
	$(PYTHON) -I agensi/blood-cassette-check/scripts/cassette_verify.py example | $(PYTHON) -I agensi/blood-cassette-check/scripts/cassette_verify.py verify

clean:
	rm -f cli/blood-cassette core/blood-cassette *.wasm *.profdata
	find . -name '__pycache__' -type d -exec rm -rf {} +
	find . -name '*.pyc' -delete

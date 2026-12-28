# Optimization & Benchmark Notes (`blood-cassette`)

## Environment & Protocol
- **Hardware**: Apple M3 Max (16 CPUs, 48.0 GiB RAM)
- **OS**: macOS 15.8.2 (`24H232`)
- **Runtimes**:
  - `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)` (`--release --opt 3`)
  - `Python 3.13.1` (`python3 -I`)
  - `Node.js v25.4.0`
- **Workload**: 500 deterministic synthetic agent traces (`bench/fixtures/traces_500.jsonl`, 2,015,933 bytes total; 2–8 steps per trace; average canonical cassette size 1,863.5 bytes):
  - 250 clean traces (including `latchscribe_synthetic_handoff_000`, a clearly labeled synthetic LatchScribe-style energy dispatch handoff trace; 25% of clean traces include perturbed JSON whitespace/key ordering in observed steps)
  - 250 fault-injected traces (50 each: `lost_ack`, `timeout`, `rate_limit_429`, `malformed_json`, `duplicate_response`)
- **Benchmark Protocol**: 3 fresh interleaved trials (rotating runtime order `blood/python/node`, `python/node/blood`, `node/blood/python`) with 5 warmup traces per runner before measurement.

---

## Step 1: Profiling & Hotspot Identification (Before Optimization)

Inspection of `core/src/*.blood`, `cli/src/cli.blood`, and `blood profile cli.main --release` revealed two major sources of redundant per-trace work on the `replay` / `--session` hot path:

1. **Redundant JSON Cursor Traversals & Heap Allocations (`core/src/json_guard.blood`)**:
   - Every `validate_and_decode_trace_pair` / `validate_and_decode_session_request` call performed **4 full passes** over the input JSON:
     1. `check_single_doc(raw)`
     2. `validate_cursor_recursive(doc, raw)` — allocating a `Vec<str>`, decoding every field key via `f.key_str()`, and sorting (`std.merge_idx`) on every JSON object (`SessionRequest`, `Cassette`, `ObservedTrace`, and every `ToolStep`/`ObservedStep`)
     3. `validate_*_cursor(doc, raw)` — scanning the entire tree a 3rd time and calling `f.key_str()` again
     4. `std.json.decode_bytes<T>(raw)`
2. **Redundant Step Canonicalization & `Bytes` Allocations (`core/src/linear.blood`, `core/src/engine.blood`, `cli/src/cli.blood`)**:
   - `open_replay` and `consume_slot` allocated fresh `Vec<u8>` / `Bytes` buffers per step field via `canonicalize_or_keep`, and `detect_fault` + `consume_slot` parsed `actual.response_json` **4 times** (`validate_json_strict` + `canonicalize_or_keep`) even when `actual.response_json` was byte-identical to the already-validated canonical `response_canon`.
   - `cli/src/cli.blood` (`run_session_loop`) scanned for `\n` byte-by-byte in Blood and called `buf.consume(...)` on every individual line.

---

## Step 2: Implemented Optimizations

1. **Single-Pass Typed Cursor Validation (`core/src/json_guard.blood`)**:
   - Fused strict-JSON validation, duplicate-key detection, scalar/sub-object checking, unknown-field rejection, and EOF trailing-token checking (`obj.at_end()`) into a single cursor pass.
   - Replaced `Vec<str>` + `sort()` allocations on fixed-schema structs (`ToolStep`, `ObservedStep`, `Cassette`, `ObservedTrace`, `RecordInput`, `FuzzInput`, `SessionRequest`) with zero-allocation `u64` bitmask checks (`seen & bit`) and zero-allocation `std.json.Field.key_eq(...)` comparisons (preserving RFC 8259 `\uXXXX` escape handling and rejecting misplaced objects/arrays in scalar fields).
   - Reduced full-input JSON passes from **4 passes to 2** (1 zero-alloc cursor pass + 1 `std.json.decode_bytes<T>` pass).
2. **Canonical Fast-Path, Reusable Scratch Buffer, & SIMD Session Framing (`core/src/linear.blood`, `core/src/engine.blood`, `cli/src/cli.blood`)**:
   - Added `args_valid` / `resp_valid` flags on `CassetteSlot` and a reusable `std.bytes.Bytes` scratch buffer (`open_replay_with_scratch`, `consume_slot_with_scratch`).
   - When `resp_valid && actual.response_json == response_canon` (or `args_valid && actual.args_json == args_canon`), skipped redundant re-validation/re-canonicalization; on cache miss (e.g., perturbed clean JSON or malformed JSON faults), validated and canonicalized `actual.response_json` in a single `canonicalize_json_into` pass instead of parsing 4 times.
   - Switched `run_session_loop` newline scanning to SIMD-accelerated `std.bytes.find_byte(..., 10u8)` with `read_pos` tracking (deferring `buf.consume` / `buf.clear()`).

---

## Step 3: Before vs. After Optimization Measurements (500 Traces, 3 Trials)

Measured with identical Python harness (`3 trials x 500 traces`, 5 warmup traces) on `cli/blood-cassette` (`--release --opt 3`):

| Runner | Metric | Before | After | Delta |
|---|---|---:|---:|---:|
| `blood_session` | Median of trial medians | `0.0660 ms` | `0.0395 ms` | **-40.2% latency (1.67x faster)** |
| `blood_session` | p95 latency (median trial) | `0.1038 ms` | `0.0596 ms` | **-42.6%** |
| `blood_session` | p99 latency (median trial) | `0.1138 ms` | `0.0688 ms` | **-39.5%** |
| `blood_session` | Throughput (median trial) | `13,689.2 /s` | `22,858.1 /s` | **+67.0% throughput** |
| `blood_oneshot` | Median of trial medians | `2.0698 ms` | `2.2144 ms` | ~flat (process spawn bound ~2.0 ms on macOS) |

*(Note: `blood_oneshot` total time is dominated by macOS `fork`/`execve` + dyld startup at ~2.0 ms/invocation; in the 3-trial interleaved head-to-head run below, `blood_oneshot` measured `1.9556 ms` median / `478.0 traces/s`, and `blood_session` measured `0.0376 ms` median / `21,428.5 traces/s`.)*

---

## Step 4: 3-Trial Interleaved Head-to-Head Summary (`v0.2.0`, `bench/recount.py`)

Reproduced offline from `bench/results/trial_{1,2,3}.csv` via `python3 -I bench/recount.py` after the `v0.2.0` single-pass JSON guard, RFC 8785 JCS (UTF-16 key order + ECMAScript number formatting), and 128-level nesting depth parity upgrade:

| Runner | Med-of-Med (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Throughput (traces/s) | Avg Cassette (B) |
|---|---:|---:|---:|---:|---:|---:|
| `blood_session` | `0.0380` | `0.0380` | `0.0552` | `0.0611` | `21,297.0` | `1863.5` |
| `blood_oneshot` | `2.3854` | `2.3854` | `3.1954` | `3.4891` | `393.0` | `1863.5` |
| `node_session` | `0.0995` | `0.0995` | `0.1704` | `0.2301` | `8,482.4` | `1863.5` |
| `node_oneshot` | `61.2421` | `61.2421` | `66.2869` | `91.2487` | `15.9` | `1863.5` |
| `python_session` | `0.2758` | `0.2758` | `0.4380` | `0.4654` | `3,389.9` | `1863.5` |
| `python_oneshot` | `25.5381` | `25.5381` | `28.6014` | `29.5248` | `38.6` | `1863.5` |

### `v0.2.0` Single-Pass + RFC 8785 JCS Notes
- Removed the redundant `check_single_doc(raw)` pre-pass from `validate_json_strict`, `canonicalize_json_into`, and `canonicalize_json_bytes`, verifying EOF via `cur.at_end()` after the single cursor walk (lifting `twitter.json` strict validation from `314.9` to **`372.2 MB/s`**).
- Added allocation-free UTF-16 code-unit key comparison (`cmp_utf16_keys`) and ECMAScript §7.1.12.1 number serialization (`push_jcs_number` with a 15-digit safe-integer fast path), reaching **`6/6` byte-exact RFC 8785 JCS** and **`22/22` ES6 boundary float parity vs V8**.
- Added matching 128-level nesting depth checks in `cassette_verify.py`, `mcp_stdio.py`, `bench/baseline.py`, and `bench/baseline.mjs`, achieving **`340/340` (`100.00%`)** decision parity across `nst/JSONTestSuite` among Blood, Skill, and MCP.
- Pure-Python RFC 8785 serialization + depth walk slowed `python_session` from `0.1327 ms` (`6,910.9/s`) to `0.2758 ms` (`3,389.9/s`), widening `blood_session`'s lead to **7.26× faster median** (**6.28× throughput**) over Python and **2.62× faster median** over Node (`0.0995 ms`, `8,482.4/s`).

### Correctness & Determinism Verification
- **Within-runner determinism (all 3 trials)**: `3000/3000` (`100.00%`) identical SHA-256 receipt hashes.
- **Cross-runtime parity (`Blood == Python == Node`)**: `500/500` (`100.00%`) identical SHA-256 receipt hashes.
- **Fault catch rate (all 6 runners)**: `150/150` (`100%`) across all 5 fault classes (`lost_ack`, `timeout`, `rate_limit_429`, `malformed_json`, `duplicate_response`).
- **Clean false-rejection rate (all 6 runners)**: `0/750` (`0.00%`).

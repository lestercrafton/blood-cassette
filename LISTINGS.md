# Ecosystem Listings & Submission Copy (`blood-cassette`)

> **Ready-to-submit drafts only.** Do not post, open PRs, or publish automatically from automated runs. All benchmark numbers below match `python3 -I bench/recount.py` and `bench/optimization_notes.md` on `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)` (Apple M3 Max, macOS 15.8.2).

---

## 1. `hashgraph-online/awesome-blood`

*Rules: single alphabetical line, HTTPS URL, explicit pre-alpha notice.*

```markdown
- [blood-cassette](https://github.com/lestercrafton/blood-cassette) - Deterministic AI agent eval, linear-type cassette replay, and 5-class fault-injection harness in Blood (pre-alpha, tested on Blood `0.0.21`).
```

---

## 2. `ExtraBinoss/awesome-blood`

```markdown
### Developer Tools & Testing

- **[blood-cassette](https://github.com/lestercrafton/blood-cassette)** — Deterministic AI agent tool-call cassette replay, canonical JSON diffing, CI regression gating, and 5-class fault-injection harness (`lost_ack`, `timeout`, `rate_limit_429`, `malformed_json`, `duplicate_response`) using Blood linear types (`CassetteSlot`, `ReplayPermit`) and least-privilege capabilities (`core/` `caps: []`, `cli/` `caps: [.Stdio, .Env]`). Pre-alpha; verified on `blood 0.0.21`.
```

---

## 3. `neiii/awesome-blood` (`projects.json`)

```json
{
  "name": "blood-cassette",
  "description": "Deterministic AI agent eval, linear-type cassette replay, and 5-class fault-injection harness with a persistent --session mode and stdio MCP bridge (pre-alpha, tested on blood 0.0.21).",
  "url": "https://github.com/lestercrafton/blood-cassette",
  "category": "Testing & AI Tooling",
  "license": "MIT OR Apache-2.0",
  "blood_version": "0.0.21",
  "status": "pre-alpha",
  "tags": ["ai-agents", "cassette", "determinism", "fault-injection", "linear-types", "mcp"]
}
```

---

## 4. `build-on-blood/awesome-blood`

```markdown
- [blood-cassette](https://github.com/lestercrafton/blood-cassette) — Deterministic AI agent eval & cassette replay harness built in Blood `0.0.21` (with `0.0.25`-compatible idioms). Separates a zero-capability `core/` (`caps: []`) from a bounded stdin/stdout `cli/` (`caps: [.Stdio, .Env]`), proves step-consumption invariants with linear types (`CassetteSlot`/`ReplayPermit`), and exposes a `python3 -I` stdio MCP bridge. Pre-alpha.
```

---

## 5. `TensorBlock/awesome-mcp-servers`

```markdown
- [blood-cassette](https://github.com/lestercrafton/blood-cassette) 🔌 🏠 — Offline deterministic AI agent cassette replay, diff, and CI gate MCP server (`cassette_replay`, `cassette_diff`, `cassette_gate`). Runs via `python3 -I mcp_stdio.py` over a persistent least-privilege Blood `0.0.21` binary (`caps: [.Stdio, .Env]`, no `.Fs`/`.Net`), with 1 MiB line caps, duplicate-key/`NaN` rejection, and sliding-window rate limiting.
```

---

## 6. Official MCP Registry (`server.json` & `mcp-publisher` notes)

### `server.json` Summary

- **Name**: `io.github.lestercrafton/blood-cassette`
- **Title**: `Blood Cassette`
- **Description (94 chars, `< 100` char limit)**: `Deterministic AI agent eval, cassette replay, and 5-class fault-injection MCP server in Blood.`
- **Version**: `0.1.0`
- **Repository**: `https://github.com/lestercrafton/blood-cassette` (`source: "github"`)

### `mcp-publisher` Notes

1. Authenticate with GitHub namespace ownership for `io.github.lestercrafton/*` (`mcp-publisher login github`).
2. Validate `server.json` against `https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json` before publishing.
3. Because the MCP server invokes `./cli/blood-cassette --session` locally (or `BLOOD_CASSETTE_BIN`), tag a release containing prebuilt binaries or document `make build` (`blood 0.0.21`) as a prerequisite in the registry README snippet.
4. Run `mcp-publisher validate` first, then `mcp-publisher publish` once the tag and GitHub repo are live.

---

## 7. Agensi Submission Description

**Title**: `blood-cassette-check` (`agensi/blood-cassette-skill-v0.1.0.zip`)

**Short Description**:
Verify deterministic AI agent tool-call cassettes, enforce single-use step replay, and detect lost-ack, timeout, HTTP 429, malformed JSON, and duplicate responses offline without calling external providers.

**Submission Summary**:
- **Bundle**: `agensi/blood-cassette-skill-v0.1.0.zip` (`blood-cassette-check/SKILL.md` + `blood-cassette-check/scripts/cassette_verify.py`).
- **Execution**: Zero-dependency Python 3.10+ standard library, runs under `python3 -I` (`demo`, `example`, `verify`) with zero network calls, zero credentials, and a 1 MiB input cap.
- **Checks**: `blood-cassette/v1` schema strictness, recursive duplicate-key rejection (including escaped Unicode keys), `NaN`/`Infinity` rejection, canonical JSON argument/response diffing, monotonic single-use step accounting, and 100% deterministic classification of `lost_ack`, `timeout`, `rate_limit_429`, `malformed_json`, and `duplicate_response`.
- **Honest scope**: Verifies supplied trace evidence offline; does not authenticate remote providers or execute live agent tools.

---

## 8. `anomalyco/blood#2799` Comment (Record / Replay of Service Calls)

```markdown
We built a minimal open-source harness ([`blood-cassette`](https://github.com/lestercrafton/blood-cassette)) to test deterministic cassette record/replay and capability containment in Blood today. Tested on `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)` (macOS 15.8.2 arm64, `BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1`).

What worked cleanly on `0.0.21`:
- **Pure core + minimal CLI split**: `core/` declares `caps: []` and `cli/` declares `caps: [.Stdio, .Env]` (verified that `std.os.args()` and `std.sys.Env.Test` require `.Env`, whereas `.Fs`/`.Net`/`.Process`/`.Ffi` remain withheld).
- **Simulated CLI record/replay tests**: `cli/src/cli_tests.blood` runs `record`, `replay`, `diff`, `gate`, `fuzz`, and `--session` deterministically inside `provide { std.sys.Env.Test, std.sys.Stdio.Capture }` using `Env.TestControl.push_arg`, `Stdio.CaptureControl.feed_text`, and `Stdio.CaptureControl.stdout_text()?`.
- **Compile-time step accounting**: `CassetteSlot` and `ReplayPermit` are `linear` structs stored in `std.Vec.new_linear<CassetteSlot>()` and drained via `std.Vec.drain_with(move slots)` so skipped or double-consumed steps fail at check time (`linear_not_consumed`, `use_after_move`).

Runnable repro from the repo (`blood test` + negative bypass checks):
```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
blood --json check
blood test
python3 -I bench/verify_negative.py
```

The 6 fixtures in `negative/*.txt` verify `blood --json check` rejects `linear_slot_skipped.txt` (`linear_not_consumed`), `linear_slot_double_consume.txt` (`use_after_move`), `cli_fs_escape.txt` (`service_wiring`), `core_stdio_escape.txt` (`service_wiring`), `immutable_borrow_mut.txt` (`cannot_mutate_immutable_borrow`), and `unhandled_json_error.txt` (`unhandled_failure`).

One ergonomics note from `0.0.21`: `std.json.decode_bytes<T>` rejects duplicate keys and `NaN`/`Infinity` but ignores unknown fields, so strict schema decoding required a `std.json.Cursor` pre-pass (`core/src/json_guard.blood`).
```

---

## 9. `anomalyco/blood#2962` Comment

```markdown
Sharing a concrete data point from building [`blood-cassette`](https://github.com/lestercrafton/blood-cassette) on `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)` (macOS 15.8.2 arm64, `BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1`).

Across `core/` (`caps: []`) and `cli/` (`caps: [.Stdio, .Env]`):
1. **Deterministic seeded tests in both VM and release**: Writing `test "name" (seed: u64)` with `let t = std.tape.fresh(seed)` inside the test body passes under `blood test`, `blood test --seeds 256 --engine vm`, and `blood test --seeds 256 --release` (whereas putting `mut t: std.Tape` in the test signature fails `--release`).
2. **Linear `Vec<CassetteSlot>` drainage**: When `CassetteSlot` is `linear`, `std.Vec.drain_with(move slots)` cleanly satisfies linear consumption, while dropping `slots` or consuming a slot twice is caught statically by `blood --json check`.
3. **Negative fixtures & repro**:
```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
blood --json check
blood test --seeds 256 --engine vm
blood test --seeds 256 --release
python3 -I bench/verify_negative.py
```
4. **Capability boundary observation**: In `0.0.21`, `std.os.args()` and `std.sys.Env.Test` require `.Env` in `caps` (bare `caps: [.Stdio]` fails with `service_wiring`), and `std.os.Argv` requires `.Ffi`. Keeping `cli/` at `caps: [.Stdio, .Env]` cleanly blocks `.Fs`/`.Net`/`.Process` while preserving offline `Stdio.Capture` + `Env.Test` testability.
```

---

## 10. Discord (`#blood-lang`)

```text
Built `blood-cassette` (MIT OR Apache-2.0, pre-alpha on `blood 0.0.21`) — a deterministic AI agent eval, cassette replay, and 5-class fault-injection harness in Blood!

Highlights:
- `core/` (`caps: []`): strict `std.json.Cursor` validator, canonical JSON normalizer, linear `CassetteSlot`/`ReplayPermit` (you literally can't skip or double-consume an expected tool step at compile time), and 5 fault classes (`lost_ack`, `timeout`, `rate_limit_429`, `malformed_json`, `duplicate_response`).
- `cli/` (`caps: [.Stdio, .Env]`): no `.Fs`/`.Net`/`.Process`/`.Ffi`, 1 MiB bounded stdin, `--session` persistent mode, plus `Stdio.Capture` + `Env.Test` CLI tests and 6 negative `blood --json check` fixtures.
- 500-trace synthetic benchmark (3 interleaved trials on Apple M3 Max): `blood --session` hits **0.0376 ms** median (`21,428.5 traces/s`) vs **0.0972 ms** Node v25.4 (`8,913.3/s`) and **0.1327 ms** Python 3.13 (`6,910.9/s`), with 100% SHA-256 receipt parity across all 3 runtimes and 100% fault catch / 0% clean false rejections.
- Also includes a `python3 -I` stdio MCP bridge (`mcp_stdio.py`) and an offline Agensi skill bundle.

Repo: https://github.com/lestercrafton/blood-cassette (happy to hear feedback on the `0.0.25`-idiom style and `Cursor` JSON guard!)
```

---

## 11. Show HN Draft

**Title**: Show HN: Blood-Cassette – Deterministic AI agent cassette replay in Blood (`0.0.21`)

**Body**:
```text
Hi HN,

I built `blood-cassette` (MIT OR Apache-2.0, pre-alpha), a deterministic AI agent tool-call replay, diff, CI gate, and fault-injection harness written in Anomaly's Blood programming language (`blood 0.0.21`, using `0.0.25`-compatible idioms).

The idea is simple: when an agent calls tools and crashes, retries, hits HTTP 429s, or gets truncated JSON back, you shouldn't just diff final text—you want deterministic step-by-step replay where skipped or double-consumed steps are caught at compile time.

How it is structured:
- `core/` (`caps: []`, zero capabilities): validates JSON strictly via a single-pass `std.json.Cursor` check (rejecting duplicate keys including Unicode-escaped keys, unknown fields, trailing tokens, and `NaN`/`Infinity`), canonicalizes tool arguments/responses, and models expected tool steps as linear `CassetteSlot` / `ReplayPermit` values drained via `std.Vec.drain_with`. Six negative compiler fixtures (`negative/*.txt`) verify `blood --json check` rejects skipped slots (`linear_not_consumed`), double consumption (`use_after_move`), and capability escapes (`service_wiring`).
- `cli/` (`caps: [.Stdio, .Env]`): no filesystem, network, process, clock, or FFI capabilities. Reads 1 MiB-bounded JSON from stdin (`record`, `replay`, `diff`, `gate`, `fuzz`) or runs as a persistent newline-delimited `--session` loop.
- `mcp_stdio.py`: a stdlib-only `python3 -I` stdio MCP server (`cassette_replay`, `cassette_diff`, `cassette_gate`) backed by `cli/blood-cassette --session`, with a 1 MiB line cap, duplicate-key/`NaN` rejection, sliding-window rate limit, and zero filesystem path parameters.

On 500 synthetic traces across 3 interleaved trials on an Apple M3 Max (macOS 15.8.2, `blood 0.0.21`, `Python 3.13.1`, `Node.js v25.4.0`):
- `blood_session`: `0.0376 ms` median (`0.0549 ms` p95, `21,428.5 traces/s`) — after a cursor-fusion & scratch-buffer optimization pass that cut median latency by 40.2% (`0.0660 ms` -> `0.0395 ms`)
- `node_session`: `0.0972 ms` median (`0.1584 ms` p95, `8,913.3 traces/s`)
- `python_session`: `0.1327 ms` median (`0.2070 ms` p95, `6,910.9 traces/s`)
- `blood_oneshot`: `1.9556 ms` median (`478.0 traces/s`) vs `python_oneshot` `22.6786 ms` (`43.5/s`) and `node_oneshot` `57.8248 ms` (`16.9/s`)
- 100% fault catch across 5 classes (`lost_ack`, `timeout`, `rate_limit_429`, `malformed_json`, `duplicate_response`), 0/750 clean false rejections, and 500/500 identical SHA-256 receipt hashes across Blood, Python, and Node.

What this does not prove: the benchmark traces are synthetic (offline trace checking, not live LLM execution or provider cryptographic attestation), Blood itself is pre-alpha (`0.0.21`), and the Wasm32 cdylib check was skipped locally because `wasm-ld` is not installed.

Repo: https://github.com/lestercrafton/blood-cassette
```

---

## 12. Lobsters Draft

**Title**: `blood-cassette`: Linear-typed AI agent cassette replay and fault injection in Blood

**Body / Comment**:
```text
Built `blood-cassette` (MIT OR Apache-2.0, pre-alpha on `blood 0.0.21`) to explore two features of Anomaly's Blood language on a practical CLI/MCP workload: capability sets (`caps: []` / `caps: [.Stdio, .Env]`) and linear types (`CassetteSlot` / `ReplayPermit`) for protocol step accounting.

Key design points:
1. **Compile-time step accounting**: Expected cassette steps are turned into `linear struct CassetteSlot` values inside a linear `Vec<CassetteSlot>`, drained via `std.Vec.drain_with(move slots)`. Dropping a slot (`linear_not_consumed`) or consuming it twice (`use_after_move`) is a compile-time error, tested via 6 negative fixtures in `negative/*.txt` (`python3 -I bench/verify_negative.py`).
2. **Least-privilege capability split**: Pure parsing, canonicalization, and replay logic live in `core/` (`caps: []`). The `cli/` binary declares `caps: [.Stdio, .Env]` (in `0.0.21`, `std.os.args()` and `std.sys.Env.Test` require `.Env`, while `std.os.Argv` requires `.Ffi`), strictly omitting `.Fs`, `.Net`, `.Process`, `.Clock`, `.Random`, `.Db`, and `.Ffi`.
3. **Strict JSON cursor pre-pass**: `std.json.decode_bytes<T>` rejects duplicate keys and `NaN`/`Infinity` but ignores unknown struct fields. `core/src/json_guard.blood` runs a fused single-pass `std.json.Cursor` check with `u64` field bitmasks and `Field.key_eq` before decoding.
4. **Measured optimization & 500-trace benchmark** (`python3 -I bench/recount.py`, Apple M3 Max, 3 interleaved trials):
   - Eliminating redundant cursor passes and adding a canonical scratch fast-path + SIMD `find_byte` session framing reduced `blood --session` median latency from `0.0660 ms` to `0.0395 ms` (-40.2%).
   - In the 3-trial head-to-head run: `blood_session` measured `0.0376 ms` median (`21,428.5/s`), `node_session` `0.0972 ms` (`8,913.3/s`), `python_session` `0.1327 ms` (`6,910.9/s`), with 500/500 cross-runtime SHA-256 receipt parity and 100% catch across all 5 synthetic fault classes (`lost_ack`, `timeout`, `rate_limit_429`, `malformed_json`, `duplicate_response`).

Limitations: pre-alpha compiler (`0.0.21`), synthetic 500-trace offline fixtures, no cryptographic attestation, 1 MiB input bound, and Wasm32 cdylib skipped locally (`wasm-ld` absent).

Repo: https://github.com/lestercrafton/blood-cassette
```

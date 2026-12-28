# Ecosystem Listings & Submission Copy (`blood-cassette v0.2.0`)

> **Live GitHub submissions** are tracked directly on GitHub; **manual-login venues** (Official MCP Registry, Agensi, Discord, Show HN, Lobsters) are ready-to-paste below. All numbers match `python3 -I bench/recount.py` and `python3 -I bench/recount_accepted.py` on `blood 0.0.21 (#6a1e4800, store vintage #84dcf744)` (Apple M3 Max, macOS 15.8.2).

---

## 1. `hashgraph-online/awesome-blood` (Open PR `#238`)

```markdown
- [blood-cassette](https://github.com/lestercrafton/blood-cassette) - Deterministic AI agent eval, linear-type cassette replay, RFC 8785 JCS canonicalization, and 5-class fault-injection harness in Blood (v0.2.0, pre-alpha, tested on Blood `0.0.21`).
```

---

## 2. `ExtraBinoss/awesome-blood`

```markdown
- [blood-cassette](https://github.com/lestercrafton/blood-cassette) — Deterministic AI agent tool-call cassette replay, RFC 8785 JCS canonicalization (`6/6` vectors, `22/22` ES6 floats), CI regression gating, and 5-class fault-injection harness using Blood linear types (`CassetteSlot`, `ReplayPermit`) and least-privilege capabilities (`core/` `caps: []`, `cli/` `caps: [.Stdio, .Env]`). Pre-alpha; verified on `blood 0.0.21`.
```

---

## 3. `neiii/awesome-blood` (`projects.json`, Open PR `#110`)

```json
{
  "name": "blood-cassette",
  "description": "Deterministic AI agent eval, linear-type cassette replay, RFC 8785 JCS JSON guard, and 5-class fault-injection harness with a persistent --session mode and stdio MCP bridge (v0.2.0, pre-alpha, tested on blood 0.0.21).",
  "url": "https://github.com/lestercrafton/blood-cassette",
  "category": "Testing & AI Tooling",
  "license": "MIT OR Apache-2.0",
  "blood_version": "0.0.21",
  "status": "pre-alpha",
  "tags": ["ai-agents", "cassette", "determinism", "fault-injection", "jcs", "linear-types", "mcp"]
}
```

---

## 4. `build-on-blood/awesome-blood` (Open PR `#39`)

```markdown
- [blood-cassette](https://github.com/lestercrafton/blood-cassette) — Deterministic AI agent eval & cassette replay harness built in Blood `0.0.21` (v0.2.0). Zero-capability `core/` (`caps: []`), minimal `cli/` (`caps: [.Stdio, .Env]`), linear step accounting (`CassetteSlot`/`ReplayPermit`), single-pass strict JSON guard + `6/6` RFC 8785 JCS, `340/340` JSONTestSuite Blood/MCP/Skill parity, and `python3 -I` stdio MCP bridge. Pre-alpha.
```

---

## 5. `punkpeye/awesome-mcp-servers` & `TensorBlock/awesome-mcp-servers` (`#13245` Merged)

```markdown
- [blood-cassette](https://github.com/lestercrafton/blood-cassette) 🔌 🏠 — Offline deterministic AI agent cassette replay, diff, and CI gate MCP server (`cassette_replay`, `cassette_diff`, `cassette_gate`). Runs via `python3 -I mcp_stdio.py` over a least-privilege Blood `0.0.21` binary (`caps: [.Stdio, .Env]`, no `.Fs`/`.Net`), with 1 MiB caps, 128-level depth guard, duplicate-key/`NaN`/unknown-field rejection, and `6/6` RFC 8785 JCS.
```

---

## 6. Official MCP Registry (`server.json` & `mcp-publisher` — Manual Login)

- **Name**: `io.github.lestercrafton/blood-cassette`
- **Title**: `Blood Cassette`
- **Description (94 chars, `< 100` char limit)**: `Deterministic AI agent eval, cassette replay, and 5-class fault-injection MCP server in Blood.`
- **Version**: `0.2.0`
- **Repository**: `https://github.com/lestercrafton/blood-cassette` (`source: "github"`)

Steps:
1. Install `mcp-publisher` and run `mcp-publisher login github`.
2. `mcp-publisher validate` (against `https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json`).
3. `mcp-publisher publish`.

---

## 7. Agensi Upload (`agensi/blood-cassette-skill-v0.2.0.zip` — Manual Upload)

**Title**: `blood-cassette-check` (`v0.2.0`)

**Short Description**:
Verify deterministic AI agent tool-call cassettes with RFC 8785 JCS canonicalization, single-use step replay, 128-level depth guard, and 5-class fault detection offline (`python3 -I`).

**Highlights**:
- **`nst/JSONTestSuite` (`1ef36fa01286`, MIT)**: `340/340` decision parity with the compiled Blood `0.0.21` binary and `mcp_stdio.py` (`93/95` `y_*`, `188/188` `n_*` rejected, `0` crashes; rejects duplicate keys, `NaN`/`Infinity`, and unknown fields that stock Python/Node accept).
- **RFC 8785 JCS (`cyberphone/json-canonicalization` @ `32a48195b9b2`, Apache-2.0)**: `6/6` byte-exact official vectors + `22/22` ES6 boundary floats matching V8.
- **`sierra-research/tau-bench` (`59a200c6d575`, MIT, 165 tasks)**: `0/165` clean false rejects, `156/156` catch on all 5 fault & 5 drift classes, `1,725/1,725` verdict parity with Blood `0.0.21`.

---

## 8. Discord (`#blood-lang` — Ready to Paste)

```text
Shipped `blood-cassette v0.2.0` (MIT OR Apache-2.0, pre-alpha on `blood 0.0.21`)!

What's new in v0.2.0 (driven by testing against 4 accepted external suites):
- **True single-pass `std.json.Cursor` guard + full RFC 8785 JCS**: removed the redundant pre-scan, added allocation-free UTF-16 code-unit key sorting + ECMAScript §7.1.12.1 number formatting (15-digit safe-int fast path). Hits **6/6 byte-exact** official RFC 8785 vectors + **22/22 ES6 boundary floats vs V8**, and **372.2 MB/s** strict validation on `twitter.json` (631,514 B; +18.2% over v0.1.0).
- **340/340 Blood == Skill == MCP parity** on `nst/JSONTestSuite` (93/95 `y_*` rejecting only the 2 dup-key cases, 188/188 `n_*` rejected, 0 crashes, 128-level depth guard everywhere).
- **Real `tau-bench` (165 airline+retail tasks, mock responses)**: `blood_session` hits **0.0285 ms med (29,163.7 traces/s)** vs Node `0.0631 ms` (13,662.6/s) and Python `0.1684 ms` (5,419.6/s), **1,725/1,725** SHA-256 receipt parity, **15/15** MCP checks.
- **500-trace synthetic suite**: `blood_session` **0.0380 ms med (21,297.0/s)** vs Node `0.0995 ms` (8,482.4/s) and Python `0.2758 ms` (3,389.9/s).

Release: https://github.com/lestercrafton/blood-cassette/releases/tag/v0.2.0
```

---

## 9. Show HN Draft (Ready to Paste)

**Title**: Show HN: Blood-Cassette v0.2 – Linear-typed, RFC 8785 agent cassette replay in Blood

```text
Hi HN,

I built `blood-cassette v0.2.0` (MIT OR Apache-2.0, pre-alpha), a deterministic AI agent tool-call replay, diff, CI gate, and 5-class fault-injection harness written in Anomaly's Blood language (`blood 0.0.21`).

Why it exists (three reusable pieces):
1. Compile-time linear step accounting (`core/src/linear.blood`): expected tool steps are `linear` structs (`CassetteSlot` / `ReplayPermit`) drained via `std.Vec.drain_with`. Dropping or double-consuming a step is a compile error (`linear_not_consumed`, `use_after_move`), checked by 6 negative fixtures.
2. Single-pass strict `std.json.Cursor` guard + RFC 8785 JCS (`core/src/json_guard.blood`): rejects unknown fields (`smuggled_path`, which even stock Blood `std.json.decode_bytes<T>` ignores), duplicate keys (incl. `\u0061` vs `a`), trailing tokens, and `NaN`/`Infinity`. v0.2.0 hits 6/6 byte-exact official RFC 8785 vectors + 22/22 ES6 boundary floats vs V8.
3. Zero-capability `core/` (`caps: []`), minimal `cli/` (`caps: [.Stdio, .Env]`, no `.Fs`/`.Net`/`.Process`/`.Ffi`), and a `python3 -I` stdio MCP bridge (`mcp_stdio.py`) with 1 MiB caps and 128-level nesting depth parity.

Verified on 4 accepted external suites (`python3 -I bench/recount_accepted.py`, Apple M3 Max, `blood 0.0.21`, Python 3.13.1, Node v25.4.0):
- `nst/JSONTestSuite` (`1ef36fa01286`): 340/340 parity across Blood/Skill/MCP (93/95 `y_*`, 188/188 `n_*` rejected, 0 crashes). Stock Python accepted `NaN`/`Infinity`/`-Infinity`, duplicate keys, and `smuggled_path`; stock Node accepted duplicate keys and `smuggled_path`.
- RFC 8785 JCS (`cyberphone/json-canonicalization`): 6/6 byte-exact + 22/22 ES6 floats vs V8.
- `sierra-research/tau-bench` (165 airline+retail tasks, mock responses): `blood_session` 0.0285 ms med (29,163.7/s) vs Node 0.0631 ms (13,662.6/s) and Python 0.1684 ms (5,419.6/s); 1,725/1,725 SHA-256 parity; 15/15 MCP checks.
- `nativejson-benchmark` `twitter.json` (631,514 B): 372.2 MB/s single-pass strict validation; 189.9 MB/s strict RFC 8785 canonicalization (5.98x faster than strict Python 31.7 MB/s, tied with non-strict Node 190.2 MB/s).

Limitations: pre-alpha compiler (`0.0.21`), synthetic/mocked tool responses, no cryptographic signing/attestation, `es6testfile100m.txt.gz` not run locally, 1 MiB input bound, Wasm32 skipped locally (`wasm-ld` absent).

Repo: https://github.com/lestercrafton/blood-cassette
```

---

## 10. Lobsters Draft (Ready to Paste)

**Title**: `blood-cassette v0.2`: Linear-typed, RFC 8785 agent cassette replay in Blood

```text
Updated `blood-cassette` to `v0.2.0` (MIT OR Apache-2.0, pre-alpha on `blood 0.0.21`) after testing against four accepted public suites: `nst/JSONTestSuite`, RFC 8785 JCS, `sierra-research/tau-bench` (165 tasks), and `nativejson-benchmark` `twitter.json`.

Key highlights:
- `core/` (`caps: []`) models expected tool steps as linear `CassetteSlot`/`ReplayPermit` values (`linear_not_consumed`, `use_after_move` verified by 6 negative compiler fixtures).
- Single-pass `std.json.Cursor` guard catches unknown fields (`smuggled_path`, ignored by stock `std.json.decode_bytes<T>`), duplicate keys, trailing tokens, and `NaN`/`Infinity`.
- v0.2.0 adds allocation-free UTF-16 code-unit key sorting + ECMAScript number formatting (`6/6` official RFC 8785 vectors, `22/22` ES6 boundary floats vs V8) and 128-level nesting depth parity across Blood, MCP, Skill, Python, and Node (`340/340` JTS decision parity).
- Performance (Apple M3 Max, 3 interleaved trials): `twitter.json` strict validation **372.2 MB/s** (`+18.2%` from dropping the redundant pre-scan), RFC 8785 canonicalization **189.9 MB/s** (vs Python `31.7 MB/s`, non-strict Node `190.2 MB/s`), and real `tau-bench` session replay **0.0285 ms med (29,163.7 traces/s)** with `1,725/1,725` SHA-256 receipt parity.

Limitations: pre-alpha compiler (`0.0.21`), mock tool responses on `tau-bench`, no cryptographic signing/attestation, `es6testfile100m.txt.gz` not run locally, 1 MiB input bound, Wasm32 skipped locally (`wasm-ld` absent).

Repo: https://github.com/lestercrafton/blood-cassette
```

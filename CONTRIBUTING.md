# Contributing to `blood-cassette`

Thank you for your interest in contributing to `blood-cassette`.

## Licensing

`blood-cassette` is dual-licensed under **MIT OR Apache-2.0** (`LICENSE-MIT` and `LICENSE-APACHE`).
Unless you explicitly state otherwise, any contribution intentionally submitted for inclusion in this repository is dual-licensed under both MIT and Apache-2.0 without additional terms or conditions.

## Toolchain & Environment

- Tested Blood toolchain: `blood 0.0.21` (written with `0.0.25`-compatible idioms).
- Always pin offline, non-updating toolchain settings when running checks locally:

```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
```

- Never run `blood update` or add network calls inside build/test scripts.
- Never commit `.blood/`, compiled binaries, `*.wasm`, `*.profdata`, or `__pycache__/`.

## Blood Coding & Capability Rules

1. **Least-privilege capabilities**:
   - `core/` MUST remain `caps: []` (pure logic, no filesystem, network, stdio, process, or FFI).
   - `cli/` MUST remain `caps: [.Stdio, .Env]` (no `.Fs`, `.Net`, `.Process`, `.Clock`, `.Random`, `.Db`, or `.Ffi`).
2. **`0.0.25`-compatible idioms**:
   - Declare `namespace` at the top of every `.blood` file and specify explicit `pub`/`priv` visibility.
   - Use public accessor methods for cross-package reads of `priv` fields.
   - Never name user types `Self` or root primitive names (`u8`..`u64`, `i8`..`i64`, `f32`, `f64`, `bool`, `str`).
   - Avoid triangular pair loops (`for i in 0..n { for j in (i+1)..n { ... } }`).
   - Write release-compatible property tests as `test "name" (seed: u64)` with `let t = std.tape.fresh(seed)` inside the body.
   - Validate untrusted JSON strictly with `std.json.Cursor` (exact allowed fields, recursive unescaped duplicate-key checks via `Field.key_str()`, and RFC 8259 number validation) before `std.json.decode_bytes<T>`.
   - Use overflow-safe arithmetic (`checked_add`, `checked_sub`, `checked_mul`, or explicit guards).
   - Never use `std.crypto`, `pkg/tls`, `pkg/jwt`, or `std.hash` BLAKE3.
3. **Linear step accounting**:
   - Linear types (`CassetteSlot`, `ReplayPermit`) must always be consumed along all paths; add negative compiler fixtures under `negative/` for any new compile-time safety invariant.
4. **Python helpers (`mcp_stdio.py`, `agensi/`, `bench/`)**:
   - Python 3.10+ standard library only; must run cleanly under `python3 -I` with `PYTHONDONTWRITEBYTECODE=1`.

## Required Verification Before Submitting

```sh
export BLOOD_TOOLCHAIN_AUTO=0 BLOOD_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
blood --json check
blood lint
blood test
blood test --seeds 256 --engine vm
blood test --seeds 256 --release
python3 -I bench/verify_negative.py
python3 -I bench/test_mcp.py
python3 -I agensi/blood-cassette-check/scripts/cassette_verify.py demo
```

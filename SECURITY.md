# Security Policy

## Supported Versions

Security fixes apply to the current `blood-cassette` `0.1.x` release line and the `blood-cassette/v1` schema.

## Trust Boundaries & Architecture

`blood-cassette` separates pure trace verification from process and editor integration through Blood's capability system and isolated Python wrappers:

- **`core/` (`caps: []`)**: Zero capabilities. Cannot access the filesystem, network, stdio, environment, clock, randomness, subprocesses, or FFI. Uses Blood linear types (`CassetteSlot`, `ReplayPermit`) so expected tool-call steps cannot be silently skipped or double-consumed.
- **`cli/` (`caps: [.Stdio, .Env]`)**: Reads JSON payloads from stdin (capped at 1 MiB) and writes structured JSON receipts to stdout. It has no `.Fs`, `.Net`, `.Process`, or `.Ffi` capabilities.
- **`mcp_stdio.py` (`python3 -I`)**:
  - Runs in Python isolated mode (`-I`) using standard library modules only.
  - Enforces a 1 MiB (`1,048,576`-byte) line cap on stdin JSON-RPC requests.
  - Rejects duplicate JSON object keys at all nesting levels and rejects non-RFC-8259 `NaN`, `Infinity`, and `-Infinity` literals.
  - Applies a sliding-window rate limit and returns `isError: true` denials cleanly.
  - Exposes inline-object tools only (`additionalProperties: false`, no filesystem path parameters) and strips/avoids filesystem paths, environment variables, and Python tracebacks in error responses.
- **`agensi/blood-cassette-check/scripts/cassette_verify.py` (`python3 -I`)**:
  - Offline stdlib-only verifier with a 1 MiB input bound, recursive duplicate-key rejection, `NaN`/`Infinity` rejection, and zero network or external provider calls.

## Explicit Non-Goals ("What This Does Not Prove")

- `blood-cassette` verifies structural, ordering, canonical JSON, and fault-classification invariants over **supplied** cassette/trace inputs. It does **not** cryptographically authenticate remote providers, verify TLS certificates, or attest that a real tool execution occurred.
- Blood's unaudited cryptography and TLS packages (`std.crypto`, `pkg/tls`, `pkg/jwt`) are intentionally never used.
- `blood-cassette` does not sandbox external tools executed by an agent runtime outside this harness.

## Reporting a Vulnerability

If you discover a security issue (such as a parser panic, capability boundary bypass, linear-type soundness bypass, path/traceback leak in `mcp_stdio.py`, or resource exhaustion):

1. **Do not** open a public issue with exploit details before coordination.
2. Report the issue privately to the repository maintainer (Lester Crafton) with:
   - Affected component (`core/`, `cli/`, `mcp_stdio.py`, or `agensi/`) and tested Blood/Python version.
   - A minimal, redacted reproduction payload (no credentials, API keys, or private customer traces).
   - Expected vs. observed behavior.
3. Initial acknowledgement target: within 72 hours, with a coordinated fix and regression fixture in `negative/` or `bench/test_mcp.py`.

#!/usr/bin/env python3
"""Offline deterministic agent cassette verifier & fault-injection demo. Python 3.10+, stdlib."""

import argparse
import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

VERSION = "0.2.0"
SCHEMA_VERSION = "blood-cassette/v1"
MAX_INPUT_BYTES = 1_048_576
MAX_JSON_DEPTH = 128
U64_MAX = (1 << 64) - 1

ALLOWED_STATUSES = frozenset({
    "ok",
    "lost_ack",
    "timeout",
    "rate_limit_429",
    "malformed_json",
    "duplicate_response",
})

ALLOWED_ENVELOPE_KEYS = frozenset({"cassette", "observed"})
ALLOWED_CASSETTE_KEYS = frozenset({"version", "cassette_id", "seed", "steps"})
ALLOWED_TOOL_STEP_KEYS = frozenset({
    "step",
    "call_id",
    "tool",
    "args_json",
    "response_json",
    "expected_status",
    "fault",
})
ALLOWED_OBSERVED_KEYS = frozenset({"cassette_id", "steps"})
ALLOWED_OBSERVED_STEP_KEYS = frozenset({
    "step",
    "call_id",
    "tool",
    "args_json",
    "response_json",
    "status",
    "http_status",
    "latency_ms",
    "ack_received",
    "response_count",
})


def is_u64(val: object) -> bool:
    return type(val) is int and 0 <= val <= U64_MAX


def is_ident(val: object) -> bool:
    return type(val) is str and bool(val.strip()) and len(val) <= 256


def _reject_constant(token: str) -> None:
    raise ValueError(f"Non-RFC-8259 numeric constant rejected: {token}")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON object key rejected: {key}")
        out[key] = val
    return out


def _check_json_depth(root: object, max_depth: int = MAX_JSON_DEPTH) -> None:
    """Iterative container nesting guard matching Blood std.json.Cursor (128 levels)."""
    stack: list[tuple[object, int]] = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            next_depth = depth + 1
            if next_depth > max_depth:
                raise ValueError(f"JSON nesting depth limit ({max_depth}) exceeded.")
            for val in node.values():
                if isinstance(val, (dict, list)):
                    stack.append((val, next_depth))
        elif isinstance(node, list):
            next_depth = depth + 1
            if next_depth > max_depth:
                raise ValueError(f"JSON nesting depth limit ({max_depth}) exceeded.")
            for val in node:
                if isinstance(val, (dict, list)):
                    stack.append((val, next_depth))


def parse_strict_json(raw: str) -> object:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Empty JSON input.")
    if len(raw.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError(f"Input exceeds {MAX_INPUT_BYTES} bytes.")
    parsed = json.loads(
        raw,
        object_pairs_hook=_unique_keys,
        parse_constant=_reject_constant,
    )
    _check_json_depth(parsed, MAX_JSON_DEPTH)
    return parsed


def format_jcs_number(val: int | float) -> str:
    """RFC 8785 §3.2.2.3 / ECMAScript §7.1.12.1 number serialization."""
    if type(val) is int:
        if -9007199254740991 <= val <= 9007199254740991:
            return str(val)
        f = float(val)
    else:
        f = val
    import math
    if not math.isfinite(f):
        raise ValueError("Non-finite JSON number rejected.")
    if f == 0.0:
        return "0"
    sign = "-" if f < 0.0 else ""
    af = -f if f < 0.0 else f
    s = repr(af)
    if "e" in s or "E" in s:
        mant, exp_str = s.lower().split("e", 1)
        exp_val = int(exp_str)
    else:
        mant = s
        exp_val = 0
    if "." in mant:
        int_part, frac_part = mant.split(".", 1)
        digits = (int_part + frac_part).lstrip("0")
        frac_len = len(frac_part)
    else:
        digits = mant.lstrip("0")
        frac_len = 0
    digits_stripped = digits.rstrip("0")
    trailing_zeros = len(digits) - len(digits_stripped)
    if not digits_stripped:
        return "0"
    k = len(digits_stripped)
    n = exp_val - frac_len + trailing_zeros + k
    if k <= n <= 21:
        return sign + digits_stripped + ("0" * (n - k))
    if 0 < n < k:
        return sign + digits_stripped[:n] + "." + digits_stripped[n:]
    if -6 < n <= 0:
        return sign + "0." + ("0" * (-n)) + digits_stripped
    sci_exp = n - 1
    exp_fmt = f"+{sci_exp}" if sci_exp >= 0 else str(sci_exp)
    if k == 1:
        return f"{sign}{digits_stripped}e{exp_fmt}"
    return f"{sign}{digits_stripped[0]}.{digits_stripped[1:]}e{exp_fmt}"


def canonical_json(obj: object) -> str:
    """RFC 8785 (JCS) canonical JSON: UTF-16 key order, ECMAScript numbers, raw UTF-8."""
    if obj is None:
        return "null"
    if type(obj) is bool:
        return "true" if obj else "false"
    if type(obj) is int or type(obj) is float:
        return format_jcs_number(obj)
    if type(obj) is str:
        return json.dumps(obj, ensure_ascii=False)
    if type(obj) is list:
        return "[" + ",".join(canonical_json(x) for x in obj) + "]"
    if type(obj) is dict:
        keys = sorted(obj.keys(), key=lambda s: s.encode("utf-16-be"))
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{canonical_json(obj[k])}" for k in keys) + "}"
    raise ValueError(f"Unsupported JSON value type: {type(obj).__name__}")


def canonicalize_json_str(raw: str) -> str:
    return canonical_json(parse_strict_json(raw))


def _check_exact_keys(obj: object, expected: frozenset[str], label: str) -> dict[str, object]:
    if type(obj) is not dict:
        raise ValueError(f"{label} must be a JSON object.")
    keys = set(obj.keys())
    unknown = sorted(keys - expected)
    if unknown:
        raise ValueError(f"{label} contains unknown field(s): {', '.join(unknown)}")
    missing = sorted(expected - keys)
    if missing:
        raise ValueError(f"{label} missing required field(s): {', '.join(missing)}")
    return obj


def _validate_fault(fault: object, label: str) -> tuple[str, int | None]:
    if type(fault) is str:
        if fault in ("Clean", "LostAck"):
            return fault, None
        raise ValueError(f"{label}.fault invalid unit variant: {fault}")
    if type(fault) is dict and len(fault) == 1:
        tag, payload = next(iter(fault.items()))
        if tag == "Timeout":
            obj = _check_exact_keys(payload, frozenset({"timeout_ms"}), f"{label}.fault.Timeout")
            if not is_u64(obj["timeout_ms"]):
                raise ValueError(f"{label}.fault.Timeout.timeout_ms must be u64.")
            return tag, int(obj["timeout_ms"])
        if tag == "RateLimit429":
            obj = _check_exact_keys(payload, frozenset({"retry_after_ms"}), f"{label}.fault.RateLimit429")
            if not is_u64(obj["retry_after_ms"]):
                raise ValueError(f"{label}.fault.RateLimit429.retry_after_ms must be u64.")
            return tag, None
        if tag == "MalformedJson":
            obj = _check_exact_keys(payload, frozenset({"truncate_at"}), f"{label}.fault.MalformedJson")
            if not is_u64(obj["truncate_at"]):
                raise ValueError(f"{label}.fault.MalformedJson.truncate_at must be u64.")
            return tag, None
        if tag == "DuplicateResponse":
            obj = _check_exact_keys(payload, frozenset({"count"}), f"{label}.fault.DuplicateResponse")
            if not is_u64(obj["count"]):
                raise ValueError(f"{label}.fault.DuplicateResponse.count must be u64.")
            return tag, None
    raise ValueError(f"{label}.fault must be a valid FaultKind.")


def validate_envelope(doc: object) -> tuple[dict[str, object], dict[str, object]]:
    root = _check_exact_keys(doc, ALLOWED_ENVELOPE_KEYS, "root")
    cassette = _check_exact_keys(root["cassette"], ALLOWED_CASSETTE_KEYS, "cassette")
    observed = _check_exact_keys(root["observed"], ALLOWED_OBSERVED_KEYS, "observed")

    if cassette["version"] != SCHEMA_VERSION:
        raise ValueError(f"Unsupported schema version: {cassette['version']!r}")
    if not is_ident(cassette["cassette_id"]):
        raise ValueError("cassette.cassette_id must be a non-empty identifier.")
    if not is_u64(cassette["seed"]):
        raise ValueError("cassette.seed must be u64.")
    if type(cassette["steps"]) is not list:
        raise ValueError("cassette.steps must be a list.")

    if not is_ident(observed["cassette_id"]):
        raise ValueError("observed.cassette_id must be a non-empty identifier.")
    if observed["cassette_id"] != cassette["cassette_id"]:
        raise ValueError("observed.cassette_id does not match cassette.cassette_id.")
    if type(observed["steps"]) is not list:
        raise ValueError("observed.steps must be a list.")

    for idx, step in enumerate(cassette["steps"]):
        label = f"cassette.steps[{idx}]"
        s = _check_exact_keys(step, ALLOWED_TOOL_STEP_KEYS, label)
        if not is_u64(s["step"]) or s["step"] != idx:
            raise ValueError(f"{label}.step must equal monotonic index {idx}.")
        if not is_ident(s["call_id"]):
            raise ValueError(f"{label}.call_id must be a non-empty identifier.")
        if not is_ident(s["tool"]):
            raise ValueError(f"{label}.tool must be a non-empty identifier.")
        if type(s["args_json"]) is not str or type(s["response_json"]) is not str:
            raise ValueError(f"{label}.args_json and response_json must be strings.")
        canonicalize_json_str(s["args_json"])
        canonicalize_json_str(s["response_json"])
        if s["expected_status"] not in ("ok", "fault"):
            raise ValueError(f"{label}.expected_status must be 'ok' or 'fault'.")
        _validate_fault(s["fault"], label)

    for idx, step in enumerate(observed["steps"]):
        label = f"observed.steps[{idx}]"
        o = _check_exact_keys(step, ALLOWED_OBSERVED_STEP_KEYS, label)
        if not is_u64(o["step"]):
            raise ValueError(f"{label}.step must be u64.")
        if not is_ident(o["call_id"]):
            raise ValueError(f"{label}.call_id must be a non-empty identifier.")
        if not is_ident(o["tool"]):
            raise ValueError(f"{label}.tool must be a non-empty identifier.")
        if type(o["args_json"]) is not str or type(o["response_json"]) is not str:
            raise ValueError(f"{label}.args_json and response_json must be strings.")
        if o["status"] not in ALLOWED_STATUSES:
            raise ValueError(f"{label}.status invalid: {o['status']!r}")
        if not is_u64(o["http_status"]) or not is_u64(o["latency_ms"]) or not is_u64(o["response_count"]):
            raise ValueError(f"{label} numeric fields must be u64.")
        if type(o["ack_received"]) is not bool:
            raise ValueError(f"{label}.ack_received must be boolean.")

    return cassette, observed


def sample() -> dict[str, object]:
    steps = [
        {
            "step": 0,
            "call_id": "call-000",
            "tool": "schedule_lookup",
            "args_json": '{"date":"2026-01-01","site":"demo-a"}',
            "response_json": '{"ok":true,"window":"09:00Z"}',
            "expected_status": "ok",
            "fault": "Clean",
        },
        {
            "step": 1,
            "call_id": "call-001",
            "tool": "dispatch_commit",
            "args_json": '{"approved":true,"window":"09:00Z"}',
            "response_json": '{"committed":true,"receipt":"R-100"}',
            "expected_status": "ok",
            "fault": "Clean",
        },
    ]
    observed_steps = [
        {
            "step": 0,
            "call_id": "call-000",
            "tool": "schedule_lookup",
            "args_json": '{"site":"demo-a","date":"2026-01-01"}',
            "response_json": '{"window":"09:00Z","ok":true}',
            "status": "ok",
            "http_status": 200,
            "latency_ms": 12,
            "ack_received": True,
            "response_count": 1,
        },
        {
            "step": 1,
            "call_id": "call-001",
            "tool": "dispatch_commit",
            "args_json": '{"window":"09:00Z","approved":true}',
            "response_json": '{"receipt":"R-100","committed":true}',
            "status": "ok",
            "http_status": 200,
            "latency_ms": 18,
            "ack_received": True,
            "response_count": 1,
        },
    ]
    return {
        "cassette": {
            "version": SCHEMA_VERSION,
            "cassette_id": "synthetic-eval-001",
            "seed": 42,
            "steps": steps,
        },
        "observed": {
            "cassette_id": "synthetic-eval-001",
            "steps": observed_steps,
        },
    }


def verify_envelope(doc: object) -> dict[str, object]:
    cassette, observed = validate_envelope(doc)
    expected_steps: list[dict[str, object]] = list(cassette["steps"])  # type: ignore[arg-type]
    observed_steps: list[dict[str, object]] = list(observed["steps"])  # type: ignore[arg-type]

    diffs: list[dict[str, object]] = []
    fault_classes: set[str] = set()
    seen_call_ids: set[str] = set()
    consumed_steps = 0

    for idx, exp in enumerate(expected_steps):
        if idx >= len(observed_steps):
            diffs.append({
                "step": exp["step"],
                "kind": "missing_step",
                "detail": f"Expected step {exp['step']} ({exp['tool']}) missing from observed trace.",
            })
            continue

        obs = observed_steps[idx]
        consumed_steps += 1
        _, timeout_ms = _validate_fault(exp["fault"], f"cassette.steps[{idx}]")

        step_faults: list[str] = []
        if obs["ack_received"] is False or obs["status"] == "lost_ack":
            step_faults.append("lost_ack")
        if (
            obs["status"] == "timeout"
            or obs["http_status"] == 504
            or (timeout_ms is not None and obs["latency_ms"] > timeout_ms)
            or obs["latency_ms"] > 30000
        ):
            step_faults.append("timeout")
        if obs["http_status"] == 429 or obs["status"] == "rate_limit_429":
            step_faults.append("rate_limit_429")

        obs_args_canon = None
        obs_resp_canon = None
        malformed = obs["status"] == "malformed_json"
        try:
            obs_args_canon = canonicalize_json_str(obs["args_json"])
        except ValueError:
            malformed = True
        try:
            obs_resp_canon = canonicalize_json_str(obs["response_json"])
        except ValueError:
            malformed = True
        if malformed:
            step_faults.append("malformed_json")

        is_dup_call_id = obs["call_id"] in seen_call_ids
        seen_call_ids.add(str(obs["call_id"]))
        if obs["response_count"] > 1 or obs["status"] == "duplicate_response" or is_dup_call_id:
            step_faults.append("duplicate_response")

        for fc in step_faults:
            fault_classes.add(fc)
            diffs.append({
                "step": exp["step"],
                "kind": "duplicate_response" if fc == "duplicate_response" else "fault_detected",
                "detail": f"Fault '{fc}' detected at step {exp['step']} (call_id={obs['call_id']}).",
            })

        if obs["step"] != exp["step"] or (obs["call_id"] != exp["call_id"] and not is_dup_call_id):
            diffs.append({
                "step": exp["step"],
                "kind": "order_mismatch",
                "detail": f"Expected step={exp['step']} call_id={exp['call_id']}, got step={obs['step']} call_id={obs['call_id']}.",
            })
        if obs["tool"] != exp["tool"]:
            diffs.append({
                "step": exp["step"],
                "kind": "tool_mismatch",
                "detail": f"Expected tool={exp['tool']}, got {obs['tool']}.",
            })

        exp_args_canon = canonicalize_json_str(str(exp["args_json"]))
        exp_resp_canon = canonicalize_json_str(str(exp["response_json"]))
        if obs_args_canon is not None and obs_args_canon != exp_args_canon:
            diffs.append({
                "step": exp["step"],
                "kind": "args_mismatch",
                "detail": f"Canonical args_json mismatch at step {exp['step']}.",
            })
        if obs_resp_canon is not None and obs_resp_canon != exp_resp_canon:
            diffs.append({
                "step": exp["step"],
                "kind": "response_mismatch",
                "detail": f"Canonical response_json mismatch at step {exp['step']}.",
            })

    if len(observed_steps) > len(expected_steps):
        for extra_idx in range(len(expected_steps), len(observed_steps)):
            extra = observed_steps[extra_idx]
            if extra["call_id"] in seen_call_ids or extra["response_count"] > 1 or extra["status"] == "duplicate_response":
                fault_classes.add("duplicate_response")
                diffs.append({
                    "step": extra["step"],
                    "kind": "duplicate_response",
                    "detail": f"Duplicate extra step call_id={extra['call_id']} at observed index {extra_idx}.",
                })
            else:
                diffs.append({
                    "step": extra["step"],
                    "kind": "extra_step",
                    "detail": f"Unexpected extra step {extra['step']} ({extra['tool']}) at observed index {extra_idx}.",
                })

    faults_detected = len(fault_classes)
    if faults_detected > 0:
        verdict = "FAULT"
    elif diffs:
        verdict = "FAIL"
    else:
        verdict = "PASS"

    return {
        "version": SCHEMA_VERSION,
        "skill_version": VERSION,
        "cassette_id": cassette["cassette_id"],
        "verdict": verdict,
        "rejected": False,
        "expected_steps": len(expected_steps),
        "consumed_steps": consumed_steps,
        "faults_detected": faults_detected,
        "fault_classes": sorted(fault_classes),
        "diffs": diffs,
        "next_action": {
            "PASS": "Trace matches cassette deterministically; safe to accept.",
            "FAULT": "Fault class detected; inspect fault_classes and diffs before retry or recovery.",
            "FAIL": "Trace drifted from cassette; inspect diffs and do not merge.",
        }[verdict],
        "evidence_limit": "Checks supplied JSON trace invariants only; does not prove live provider authenticity.",
    }


def verify_raw(raw: str) -> dict[str, object]:
    try:
        doc = parse_strict_json(raw)
        return verify_envelope(doc)
    except (ValueError, TypeError, RecursionError) as exc:
        return {
            "version": SCHEMA_VERSION,
            "skill_version": VERSION,
            "cassette_id": None,
            "verdict": "FAIL",
            "rejected": True,
            "expected_steps": 0,
            "consumed_steps": 0,
            "faults_detected": 0,
            "fault_classes": [],
            "diffs": [{"step": 0, "kind": "invalid_input", "detail": str(exc)}],
            "error": str(exc),
            "next_action": "Reject malformed or non-conforming input; fix before replaying.",
            "evidence_limit": "Checks supplied JSON trace invariants only; does not prove live provider authenticity.",
        }


def _db_connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=15)
    con.execute("PRAGMA busy_timeout=15000")
    return con


def _db_init(path: Path) -> None:
    with _db_connect(path) as con:
        con.execute("CREATE TABLE trace_store (cassette_id TEXT PRIMARY KEY, envelope TEXT NOT NULL)")
        con.commit()


def _worker(db_path: str, mode: str) -> None:
    path = Path(db_path)
    if mode == "crash_after_commit":
        env = sample()
        with _db_connect(path) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                "INSERT INTO trace_store VALUES (?, ?)",
                (env["cassette"]["cassette_id"], canonical_json(env)),
            )
            con.commit()
        os._exit(91)
    if mode == "recover":
        with _db_connect(path) as con:
            row = con.execute(
                "SELECT envelope FROM trace_store WHERE cassette_id = ?",
                ("synthetic-eval-001",),
            ).fetchone()
        if row is None:
            print(canonical_json({"recovered": False, "receipt": verify_raw("{}")}))
            return
        receipt = verify_raw(row[0])
        print(canonical_json({"recovered": True, "pid": os.getpid(), "receipt": receipt}))


def demo() -> dict[str, object]:
    tests: list[dict[str, object]] = []
    cases: dict[str, object] = {}

    def check(name: str, ok: bool) -> None:
        tests.append({"test": name, "pass": bool(ok)})

    # 1. Clean recovery (canonical key-order invariance + 2-process lost-ack SQLite recovery)
    clean_doc = sample()
    clean_res = verify_envelope(clean_doc)
    cases["clean_canonical"] = clean_res
    check(
        "Clean trace with reordered JSON keys passes with 0 faults and 0 diffs",
        clean_res["verdict"] == "PASS"
        and clean_res["consumed_steps"] == 2
        and clean_res["faults_detected"] == 0
        and clean_res["diffs"] == [],
    )

    with tempfile.TemporaryDirectory(prefix="blood-cassette-demo-") as tmp:
        db = Path(tmp) / "store.db"
        _db_init(db)
        worker_a = subprocess.run(
            [sys.executable, "-I", os.path.abspath(__file__), "_worker", str(db), "crash_after_commit"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        worker_b = subprocess.run(
            [sys.executable, "-I", os.path.abspath(__file__), "_worker", str(db), "recover"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        rec = json.loads(worker_b.stdout)
        cases["two_process_recovery"] = {
            "worker_a_exit": worker_a.returncode,
            "worker_a_stdout_bytes": len(worker_a.stdout),
            "worker_b": rec,
        }
        check(
            "Worker A crashes after commit without stdout ack (exit 91); Worker B recovers clean PASS",
            worker_a.returncode == 91
            and worker_a.stdout == ""
            and worker_b.returncode == 0
            and rec["recovered"] is True
            and rec["receipt"]["verdict"] == "PASS",
        )

    # 2. All 5 fault classes
    fault_lost_ack = sample()
    fault_lost_ack["observed"]["steps"][1]["ack_received"] = False
    fault_lost_ack["observed"]["steps"][1]["status"] = "lost_ack"
    res_lost_ack = verify_envelope(fault_lost_ack)
    cases["fault_lost_ack"] = res_lost_ack
    check(
        "Fault 1 (lost_ack) detected",
        res_lost_ack["verdict"] == "FAULT" and res_lost_ack["fault_classes"] == ["lost_ack"],
    )

    fault_timeout = sample()
    fault_timeout["cassette"]["steps"][0]["fault"] = {"Timeout": {"timeout_ms": 500}}
    fault_timeout["observed"]["steps"][0]["status"] = "timeout"
    fault_timeout["observed"]["steps"][0]["http_status"] = 504
    fault_timeout["observed"]["steps"][0]["latency_ms"] = 1200
    res_timeout = verify_envelope(fault_timeout)
    cases["fault_timeout"] = res_timeout
    check(
        "Fault 2 (timeout) detected via status/504/latency",
        res_timeout["verdict"] == "FAULT" and res_timeout["fault_classes"] == ["timeout"],
    )

    fault_429 = sample()
    fault_429["observed"]["steps"][0]["status"] = "rate_limit_429"
    fault_429["observed"]["steps"][0]["http_status"] = 429
    res_429 = verify_envelope(fault_429)
    cases["fault_rate_limit_429"] = res_429
    check(
        "Fault 3 (rate_limit_429) detected",
        res_429["verdict"] == "FAULT" and res_429["fault_classes"] == ["rate_limit_429"],
    )

    fault_malformed = sample()
    fault_malformed["observed"]["steps"][1]["status"] = "malformed_json"
    fault_malformed["observed"]["steps"][1]["response_json"] = '{"committed":true'
    res_malformed = verify_envelope(fault_malformed)
    cases["fault_malformed_json"] = res_malformed
    check(
        "Fault 4 (malformed_json / truncated JSON) detected",
        res_malformed["verdict"] == "FAULT" and res_malformed["fault_classes"] == ["malformed_json"],
    )

    fault_dup_count = sample()
    fault_dup_count["observed"]["steps"][0]["response_count"] = 2
    fault_dup_count["observed"]["steps"][0]["status"] = "duplicate_response"
    res_dup_count = verify_envelope(fault_dup_count)
    cases["fault_duplicate_response"] = res_dup_count
    check(
        "Fault 5a (duplicate_response via response_count > 1) detected",
        res_dup_count["verdict"] == "FAULT" and res_dup_count["fault_classes"] == ["duplicate_response"],
    )

    fault_dup_call_id = sample()
    fault_dup_call_id["observed"]["steps"][1]["call_id"] = "call-000"
    res_dup_call_id = verify_envelope(fault_dup_call_id)
    check(
        "Fault 5b (duplicate_response via repeated call_id) detected",
        res_dup_call_id["verdict"] == "FAULT" and "duplicate_response" in res_dup_call_id["fault_classes"],
    )

    # 3. Linear step consumption & drift detection
    drift_missing = sample()
    drift_missing["observed"]["steps"].pop()
    res_missing = verify_envelope(drift_missing)
    check(
        "Missing step fails linear consumption check",
        res_missing["verdict"] == "FAIL"
        and res_missing["consumed_steps"] == 1
        and any(d["kind"] == "missing_step" for d in res_missing["diffs"]),
    )

    drift_extra = sample()
    extra_step = copy.deepcopy(drift_extra["observed"]["steps"][1])
    extra_step["step"] = 2
    extra_step["call_id"] = "call-002"
    drift_extra["observed"]["steps"].append(extra_step)
    res_extra = verify_envelope(drift_extra)
    check(
        "Extra trailing step fails linear check",
        res_extra["verdict"] == "FAIL" and any(d["kind"] == "extra_step" for d in res_extra["diffs"]),
    )

    drift_args = sample()
    drift_args["observed"]["steps"][0]["args_json"] = '{"date":"2026-01-02","site":"demo-a"}'
    res_args = verify_envelope(drift_args)
    check(
        "Canonical args mismatch detected",
        res_args["verdict"] == "FAIL" and any(d["kind"] == "args_mismatch" for d in res_args["diffs"]),
    )

    drift_tool = sample()
    drift_tool["observed"]["steps"][0]["tool"] = "other_tool"
    res_tool = verify_envelope(drift_tool)
    check(
        "Tool mismatch detected",
        res_tool["verdict"] == "FAIL" and any(d["kind"] == "tool_mismatch" for d in res_tool["diffs"]),
    )

    # 4. Strict JSON & schema rejections
    strict_rejections: list[tuple[str, str]] = [
        ("Duplicate top-level key rejected", '{"cassette":{},"cassette":{}}'),
        ("Unicode-escaped duplicate key rejected", '{"\\u0061":1,"a":2}'),
        ("NaN literal rejected", '{"seed":NaN}'),
        ("Infinity literal rejected", '{"seed":Infinity}'),
        ("-Infinity literal rejected", '{"seed":-Infinity}'),
        ("Truncated JSON rejected", '{"cassette":'),
        ("Trailing garbage rejected", '{"a":1}{"b":2}'),
        ("Oversized >1 MiB payload rejected", '{"a":"' + ("x" * (MAX_INPUT_BYTES + 10)) + '"}'),
    ]
    for label, payload in strict_rejections:
        res = verify_raw(payload)
        check(label, res["rejected"] is True and res["verdict"] == "FAIL")

    bad_extra = sample()
    bad_extra["cassette"]["smuggled"] = 1
    check("Unknown extra field rejected", verify_raw(canonical_json(bad_extra))["rejected"] is True)

    bad_bool = sample()
    bad_bool["cassette"]["seed"] = True
    check("Boolean rejected where u64 expected", verify_raw(canonical_json(bad_bool))["rejected"] is True)

    bad_ver = sample()
    bad_ver["cassette"]["version"] = "blood-cassette/v0"
    check("Unsupported schema version rejected", verify_raw(canonical_json(bad_ver))["rejected"] is True)

    bad_nested_dup = sample()
    bad_nested_dup["observed"]["steps"][0]["args_json"] = '{"a":1,"a":2}'
    res_nested_dup = verify_envelope(bad_nested_dup)
    check(
        "Duplicate JSON key inside observed args_json flagged as malformed_json",
        res_nested_dup["verdict"] == "FAULT" and "malformed_json" in res_nested_dup["fault_classes"],
    )

    check(
        "Nesting depth 129 rejected (matching Blood 128-level limit)",
        verify_raw(("[" * 129) + ("]" * 129))["rejected"] is True,
    )
    check(
        "RFC 8785 JCS formats 56.0->56, -0.0->0, and sorts UTF-16 code units",
        canonicalize_json_str('{"\\ufb33":56.0,"\\ud83d\\ude02":-0.0}') == '{"😂":0,"דּ":56}',
    )

    return {
        "version": VERSION,
        "schema_version": SCHEMA_VERSION,
        "demo": "blood-cassette offline verification & 5-class fault suite",
        "python": sys.version.split()[0],
        "tests": tests,
        "passed": sum(1 for t in tests if t["pass"]),
        "total": len(tests),
        "cases": cases,
        "boundary": "Offline synthetic verification only; no external API calls, no network, no live agent execution.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["example", "verify", "demo", "_worker"])
    parser.add_argument("worker_args", nargs="*")
    args = parser.parse_args()

    if args.command == "_worker":
        _worker(*args.worker_args)
        return

    if args.command == "example":
        out = sample()
    elif args.command == "verify":
        raw = sys.stdin.read(MAX_INPUT_BYTES + 1)
        out = verify_raw(raw)
    else:
        out = demo()

    print(json.dumps(out, indent=2, sort_keys=True))
    if args.command == "demo" and out["passed"] != out["total"]:
        sys.exit(1)


if __name__ == "__main__":
    main()

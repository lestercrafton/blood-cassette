#!/usr/bin/env python3
"""Python 3 stdlib VCR-style JSON cassette replay + 5-class fault detector baseline."""

from __future__ import annotations

import json
import math
import sys
from typing import Any

SCHEMA_VERSION = "blood-cassette/v1"
MAX_INPUT_BYTES = 1048576
MAX_JSON_DEPTH = 128
DEFAULT_TIMEOUT_MS = 30000
U64_MAX = 18446744073709551615

TOOL_STEP_FIELDS = frozenset(
    {"step", "call_id", "tool", "args_json", "response_json", "expected_status", "fault"}
)
OBSERVED_STEP_FIELDS = frozenset(
    {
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
    }
)
CASSETTE_FIELDS = frozenset({"version", "cassette_id", "seed", "steps"})
OBSERVED_TRACE_FIELDS = frozenset({"cassette_id", "steps"})
TRACE_PAIR_FIELDS = frozenset({"cassette", "observed"})
SESSION_REQ_FIELDS = frozenset(
    {"op", "cassette_id", "seed", "steps", "cassette", "observed", "rounds"}
)


class ValidationError(Exception):
    pass


def _require_u64(val: Any, field_name: str) -> int:
    if type(val) is not int or val < 0 or val > U64_MAX:
        raise ValidationError(f"field {field_name} must be u64 (0..{U64_MAX})")
    return val


def _require_str(val: Any, field_name: str) -> str:
    if type(val) is not str:
        raise ValidationError(f"field {field_name} must be string")
    return val


def _require_bool(val: Any, field_name: str) -> bool:
    if type(val) is not bool:
        raise ValidationError(f"field {field_name} must be bool")
    return val


def _reject_constant(val: str) -> Any:
    raise ValidationError(f"non-standard JSON constant: {val}")


def _reject_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValidationError(f"duplicate JSON key: {k}")
        out[k] = v
    return out


def _check_json_depth(root: Any, max_depth: int = MAX_JSON_DEPTH) -> None:
    stack: list[tuple[Any, int]] = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            next_depth = depth + 1
            if next_depth > max_depth:
                raise ValidationError(f"JSON nesting depth limit ({max_depth}) exceeded")
            for val in node.values():
                if isinstance(val, (dict, list)):
                    stack.append((val, next_depth))
        elif isinstance(node, list):
            next_depth = depth + 1
            if next_depth > max_depth:
                raise ValidationError(f"JSON nesting depth limit ({max_depth}) exceeded")
            for val in node:
                if isinstance(val, (dict, list)):
                    stack.append((val, next_depth))


def parse_json_strict(text: str) -> Any:
    if not text or not text.strip():
        raise ValidationError("empty JSON input")
    try:
        parsed = json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_dup_keys,
        )
    except ValidationError:
        raise
    except json.JSONDecodeError as exc:
        raise ValidationError(f"invalid JSON: {exc.msg}") from exc
    _check_json_depth(parsed, MAX_JSON_DEPTH)
    return parsed


def _format_jcs_number(val: int | float) -> str:
    if type(val) is int:
        if -9007199254740991 <= val <= 9007199254740991:
            return str(val)
        f = float(val)
    else:
        f = val
    if not math.isfinite(f):
        raise ValidationError("non-finite JSON number")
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


def _canonical_jcs(obj: Any) -> str:
    if obj is None:
        return "null"
    if type(obj) is bool:
        return "true" if obj else "false"
    if type(obj) is int or type(obj) is float:
        return _format_jcs_number(obj)
    if type(obj) is str:
        return json.dumps(obj, ensure_ascii=False)
    if type(obj) is list:
        return "[" + ",".join(_canonical_jcs(x) for x in obj) + "]"
    if type(obj) is dict:
        keys = sorted(obj.keys(), key=lambda s: s.encode("utf-16-be"))
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_canonical_jcs(obj[k])}" for k in keys) + "}"
    raise ValidationError(f"unsupported JSON value type: {type(obj).__name__}")


def canonicalize_json_str(text: str) -> str:
    val = parse_json_strict(text)
    return _canonical_jcs(val)


def _check_fault_kind(val: Any) -> None:
    if isinstance(val, str):
        if val not in ("Clean", "LostAck"):
            raise ValidationError(f"unknown unit FaultKind: {val}")
        return
    if isinstance(val, dict) and len(val) == 1:
        tag, inner = next(iter(val.items()))
        expected_map = {
            "Timeout": "timeout_ms",
            "RateLimit429": "retry_after_ms",
            "MalformedJson": "truncate_at",
            "DuplicateResponse": "count",
        }
        if tag not in expected_map:
            raise ValidationError(f"unknown FaultKind variant: {tag}")
        req_key = expected_map[tag]
        if not isinstance(inner, dict) or set(inner.keys()) != {req_key}:
            raise ValidationError(f"FaultKind payload must contain field {req_key}")
        _require_u64(inner[req_key], f"fault.{tag}.{req_key}")
        return
    raise ValidationError("FaultKind must be a string or single-key object")


def _validate_tool_step(st: Any) -> None:
    if not isinstance(st, dict):
        raise ValidationError("ToolStep must be a JSON object")
    extra_st = set(st.keys()) - TOOL_STEP_FIELDS
    if extra_st:
        raise ValidationError(f"unknown ToolStep field: {sorted(extra_st)[0]}")
    for req in TOOL_STEP_FIELDS:
        if req not in st:
            raise ValidationError(f"missing ToolStep field: {req}")
    _require_u64(st["step"], "step")
    _require_str(st["call_id"], "call_id")
    _require_str(st["tool"], "tool")
    _require_str(st["args_json"], "args_json")
    _require_str(st["response_json"], "response_json")
    _require_str(st["expected_status"], "expected_status")
    _check_fault_kind(st["fault"])


def _validate_cassette(cas: Any) -> None:
    if not isinstance(cas, dict):
        raise ValidationError("Cassette must be a JSON object")
    extra = set(cas.keys()) - CASSETTE_FIELDS
    if extra:
        raise ValidationError(f"unknown Cassette field: {sorted(extra)[0]}")
    for req in CASSETTE_FIELDS:
        if req not in cas:
            raise ValidationError(f"missing Cassette field: {req}")
    _require_str(cas["version"], "version")
    if cas["version"] != SCHEMA_VERSION:
        raise ValidationError(f"unsupported cassette version: {cas['version']}")
    _require_str(cas["cassette_id"], "cassette_id")
    _require_u64(cas["seed"], "seed")
    if not isinstance(cas["steps"], list):
        raise ValidationError("steps must be a JSON array")
    for st in cas["steps"]:
        _validate_tool_step(st)


def _validate_observed(obs: Any) -> None:
    if not isinstance(obs, dict):
        raise ValidationError("ObservedTrace must be a JSON object")
    extra = set(obs.keys()) - OBSERVED_TRACE_FIELDS
    if extra:
        raise ValidationError(f"unknown ObservedTrace field: {sorted(extra)[0]}")
    for req in OBSERVED_TRACE_FIELDS:
        if req not in obs:
            raise ValidationError(f"missing ObservedTrace field: {req}")
    _require_str(obs["cassette_id"], "cassette_id")
    if not isinstance(obs["steps"], list):
        raise ValidationError("ObservedTrace.steps must be a JSON array")
    for st in obs["steps"]:
        if not isinstance(st, dict):
            raise ValidationError("ObservedStep must be a JSON object")
        extra_st = set(st.keys()) - OBSERVED_STEP_FIELDS
        if extra_st:
            raise ValidationError(f"unknown ObservedStep field: {sorted(extra_st)[0]}")
        for req in OBSERVED_STEP_FIELDS:
            if req not in st:
                raise ValidationError(f"missing ObservedStep field: {req}")
        _require_u64(st["step"], "step")
        _require_str(st["call_id"], "call_id")
        _require_str(st["tool"], "tool")
        _require_str(st["args_json"], "args_json")
        _require_str(st["response_json"], "response_json")
        _require_str(st["status"], "status")
        _require_u64(st["http_status"], "http_status")
        _require_u64(st["latency_ms"], "latency_ms")
        _require_bool(st["ack_received"], "ack_received")
        _require_u64(st["response_count"], "response_count")


def validate_trace_pair(raw_text: str) -> tuple[dict[str, Any], dict[str, Any]]:
    obj = parse_json_strict(raw_text)
    if not isinstance(obj, dict):
        raise ValidationError("input must be a JSON object")
    extra = set(obj.keys()) - TRACE_PAIR_FIELDS
    if extra:
        raise ValidationError(f"unknown request field: {sorted(extra)[0]}")
    if "cassette" not in obj or "observed" not in obj:
        raise ValidationError("missing cassette or observed")
    _validate_cassette(obj["cassette"])
    _validate_observed(obj["observed"])
    if obj["observed"]["cassette_id"] != obj["cassette"]["cassette_id"]:
        raise ValidationError(
            f"observed cassette_id {obj['observed']['cassette_id']} does not match cassette {obj['cassette']['cassette_id']}"
        )
    return obj["cassette"], obj["observed"]


def validate_session_request(raw_text: str) -> dict[str, Any]:
    obj = parse_json_strict(raw_text)
    if not isinstance(obj, dict):
        raise ValidationError("SessionRequest must be a JSON object")
    extra = set(obj.keys()) - SESSION_REQ_FIELDS
    if extra:
        raise ValidationError(f"unknown request envelope field: {sorted(extra)[0]}")
    if "op" not in obj or not isinstance(obj["op"], str):
        raise ValidationError("missing required field: op")
    if obj.get("cassette_id") is not None:
        _require_str(obj["cassette_id"], "cassette_id")
    if obj.get("seed") is not None:
        _require_u64(obj["seed"], "seed")
    if obj.get("rounds") is not None:
        _require_u64(obj["rounds"], "rounds")
    if obj.get("steps") is not None:
        if not isinstance(obj["steps"], list):
            raise ValidationError("steps must be a JSON array")
        for st in obj["steps"]:
            _validate_tool_step(st)
    if obj.get("cassette") is not None:
        _validate_cassette(obj["cassette"])
    if obj.get("observed") is not None:
        _validate_observed(obj["observed"])
    if obj.get("cassette") is not None and obj.get("observed") is not None:
        if obj["observed"]["cassette_id"] != obj["cassette"]["cassette_id"]:
            raise ValidationError(
                f"observed cassette_id {obj['observed']['cassette_id']} does not match cassette {obj['cassette']['cassette_id']}"
            )
    return obj


def _canon_or_keep(raw: str) -> str:
    try:
        return canonicalize_json_str(raw)
    except ValidationError:
        return raw


def _detect_fault(expected_fault: Any, actual: dict[str, Any], seen_call_ids: set[str]) -> str | None:
    if not actual["ack_received"] or actual["status"] == "lost_ack":
        return "lost_ack"
    timeout_threshold = DEFAULT_TIMEOUT_MS
    if isinstance(expected_fault, dict) and "Timeout" in expected_fault:
        timeout_threshold = expected_fault["Timeout"]["timeout_ms"]
    if (
        actual["status"] == "timeout"
        or actual["http_status"] == 504
        or actual["latency_ms"] > timeout_threshold
        or actual["latency_ms"] > DEFAULT_TIMEOUT_MS
    ):
        return "timeout"
    if actual["http_status"] == 429 or actual["status"] == "rate_limit_429":
        return "rate_limit_429"
    if actual["status"] == "malformed_json":
        return "malformed_json"
    try:
        parse_json_strict(actual["response_json"])
    except ValidationError:
        return "malformed_json"
    if (
        actual["response_count"] > 1
        or actual["status"] == "duplicate_response"
        or actual["call_id"] in seen_call_ids
    ):
        return "duplicate_response"
    return None


def replay_trace(cas: dict[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
    cas_steps = cas["steps"]
    obs_steps = obs["steps"]
    total_steps = len(cas_steps)
    obs_len = len(obs_steps)

    consumed_steps = 0
    faults_caught = 0
    diffs: list[dict[str, Any]] = []
    fault_classes: list[str] = []
    seen_call_ids: set[str] = set()

    for idx, exp in enumerate(cas_steps):
        args_canon = _canon_or_keep(exp["args_json"])
        resp_canon = _canon_or_keep(exp["response_json"])
        step_index = exp["step"]
        exp_call_id = exp["call_id"]
        tool = exp["tool"]

        if idx < obs_len:
            actual = obs_steps[idx]
            consumed_steps += 1
            fault_cls = _detect_fault(exp["fault"], actual, seen_call_ids)
            seen_call_ids.add(actual["call_id"])
            if fault_cls is not None:
                faults_caught += 1
                if fault_cls not in fault_classes:
                    fault_classes.append(fault_cls)
                diff_kind = "duplicate_response" if fault_cls == "duplicate_response" else "fault_detected"
                diffs.append(
                    {
                        "step": step_index,
                        "kind": diff_kind,
                        "detail": f"detected {fault_cls} on step {step_index} ({tool})",
                    }
                )
            elif actual["step"] != step_index:
                diffs.append(
                    {
                        "step": step_index,
                        "kind": "order_mismatch",
                        "detail": f"expected step {step_index}, got {actual['step']}",
                    }
                )
            elif actual["call_id"] != exp_call_id:
                diffs.append(
                    {
                        "step": step_index,
                        "kind": "order_mismatch",
                        "detail": f"expected call_id {exp_call_id}, got {actual['call_id']}",
                    }
                )
            elif actual["tool"] != tool:
                diffs.append(
                    {
                        "step": step_index,
                        "kind": "tool_mismatch",
                        "detail": f"expected tool {tool}, got {actual['tool']}",
                    }
                )
            elif _canon_or_keep(actual["args_json"]) != args_canon:
                diffs.append(
                    {
                        "step": step_index,
                        "kind": "args_mismatch",
                        "detail": f"arguments mismatch at step {step_index} ({tool})",
                    }
                )
            elif _canon_or_keep(actual["response_json"]) != resp_canon:
                diffs.append(
                    {
                        "step": step_index,
                        "kind": "response_mismatch",
                        "detail": f"response mismatch at step {step_index} ({tool})",
                    }
                )
            elif actual["status"] != "ok":
                st_copy = actual["status"]
                faults_caught += 1
                if st_copy not in fault_classes:
                    fault_classes.append(st_copy)
                diffs.append(
                    {
                        "step": step_index,
                        "kind": "fault_detected",
                        "detail": f"unexpected observed status {st_copy} at step {step_index}",
                    }
                )
        else:
            diffs.append(
                {
                    "step": step_index,
                    "kind": "missing_step",
                    "detail": f"missing observed step at index {step_index} ({tool})",
                }
            )

    extra_steps = max(0, obs_len - total_steps)
    for j in range(total_steps, obs_len):
        extra = obs_steps[j]
        dup_extra = extra["call_id"] in seen_call_ids
        seen_call_ids.add(extra["call_id"])
        if dup_extra or extra["response_count"] > 1 or extra["status"] == "duplicate_response":
            faults_caught += 1
            if "duplicate_response" not in fault_classes:
                fault_classes.append("duplicate_response")
            diffs.append(
                {
                    "step": extra["step"],
                    "kind": "duplicate_response",
                    "detail": f"duplicate response at extra step index {j} ({extra['tool']})",
                }
            )
        else:
            diffs.append(
                {
                    "step": extra["step"],
                    "kind": "extra_step",
                    "detail": f"unexpected extra step at index {j} ({extra['tool']})",
                }
            )

    if faults_caught > 0 or fault_classes:
        verdict = "FAULT"
    elif diffs or consumed_steps != total_steps or extra_steps > 0:
        verdict = "FAIL"
    else:
        verdict = "PASS"

    return {
        "version": SCHEMA_VERSION,
        "cassette_id": cas["cassette_id"],
        "verdict": verdict,
        "expected_steps": total_steps,
        "consumed_steps": consumed_steps,
        "faults_detected": faults_caught,
        "fault_classes": fault_classes,
        "diffs": diffs,
    }


def write_line(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n")
    sys.stdout.flush()


def run_session() -> int:
    while True:
        raw_line = sys.stdin.buffer.readline(MAX_INPUT_BYTES + 2)
        if not raw_line:
            break
        if len(raw_line) > MAX_INPUT_BYTES and not raw_line.endswith(b"\n"):
            # Drain remainder of oversized line
            while True:
                chunk = sys.stdin.buffer.readline(65536)
                if not chunk or chunk.endswith(b"\n"):
                    break
            write_line({"ok": False, "exit_code": 2, "error": f"session line exceeds {MAX_INPUT_BYTES} byte limit"})
            continue
        stripped = raw_line.rstrip(b"\r\n")
        if len(stripped) > MAX_INPUT_BYTES:
            write_line({"ok": False, "exit_code": 2, "error": f"session line exceeds {MAX_INPUT_BYTES} byte limit"})
            continue
        try:
            req = validate_session_request(stripped.decode("utf-8"))
            op = req["op"]
            if op == "replay":
                cas = req.get("cassette")
                obs = req.get("observed")
                if cas is None or obs is None:
                    raise ValidationError("missing required field: cassette/observed")
                rec = replay_trace(cas, obs)
                code = 0 if rec["verdict"] == "PASS" else 1
                write_line({"ok": code == 0, "exit_code": code, "result": rec})
            else:
                write_line({"ok": False, "exit_code": 2, "error": f"unknown op: {op}"})
        except (ValidationError, UnicodeDecodeError) as exc:
            write_line({"ok": False, "exit_code": 2, "error": str(exc)})
    return 0


def run_oneshot(subcmd: str) -> int:
    if subcmd != "replay":
        write_line({"ok": False, "exit_code": 2, "error": f"unknown subcommand: {subcmd}"})
        return 2
    raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        write_line({"ok": False, "exit_code": 2, "error": f"input exceeds {MAX_INPUT_BYTES} byte limit"})
        return 2
    try:
        cas, obs = validate_trace_pair(raw.decode("utf-8"))
    except (ValidationError, UnicodeDecodeError) as exc:
        write_line({"ok": False, "exit_code": 2, "error": str(exc)})
        return 2
    rec = replay_trace(cas, obs)
    code = 0 if rec["verdict"] == "PASS" else 1
    write_line(rec)
    return code


def main() -> int:
    args = sys.argv[1:]
    if len(args) != 1:
        write_line({"ok": False, "exit_code": 2, "error": "expected 1 argument (replay|--session)"})
        return 2
    if args[0] == "--session":
        return run_session()
    return run_oneshot(args[0])


if __name__ == "__main__":
    raise SystemExit(main())

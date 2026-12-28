#!/usr/bin/env python3
"""Generate 500 deterministic synthetic agent traces (clean + 5 fault classes)."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "bench" / "fixtures"
DEFAULT_OUT = FIXTURES_DIR / "traces_500.jsonl"

SCHEMA_VERSION = "blood-cassette/v1"
FAULT_CLASSES = (
    "lost_ack",
    "timeout",
    "rate_limit_429",
    "malformed_json",
    "duplicate_response",
)

TOOLS = (
    "search_docs",
    "read_file",
    "query_db",
    "summarize",
    "dispatch_plan",
    "validate_schema",
    "emit_audit",
)


def canon_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def perturbed_json(obj: Any, rng: random.Random) -> str:
    # Semantically identical JSON with unsorted keys and extra whitespace
    if isinstance(obj, dict):
        items = list(obj.items())
        rng.shuffle(items)
        inner = ", ".join(f'"{k}": {perturbed_json(v, rng)}' for k, v in items)
        return "{ " + inner + " }"
    if isinstance(obj, list):
        inner = ", ".join(perturbed_json(x, rng) for x in obj)
        return "[ " + inner + " ]"
    return json.dumps(obj)


def make_latchscribe_synthetic_handoff() -> dict[str, Any]:
    """Clearly labeled synthetic trace modeled on LatchScribe energy dispatch handoff concepts."""
    steps_spec = [
        (
            "read_simulated_schedule",
            {"env": "disposable_sim", "target_hour": 17, "window": "peak_evening"},
            {"devices_connected": False, "schedule_window": "17:00-18:00", "status": "simulated"},
        ),
        (
            "check_approval_scope",
            {"approval_id": "sim-appr-14", "approved_hour": 14, "requested_hour": 17},
            {"authorized": False, "reason": "old_approval_does_not_authorize_new_window"},
        ),
        (
            "verify_devices_disconnected",
            {"mode": "dry_run", "require_disconnected": True},
            {"all_disconnected": True, "external_calls": 0},
        ),
        (
            "record_unknowns",
            {"assumptions": ["disposable_env_only", "zero_live_actuation"]},
            {"unknowns_documented": True, "handoff_ready": True},
        ),
    ]
    cas_steps = []
    obs_steps = []
    for idx, (tool, args_obj, resp_obj) in enumerate(steps_spec):
        call_id = f"ls-synth-000-{idx}"
        args_c = canon_json(args_obj)
        resp_c = canon_json(resp_obj)
        cas_steps.append(
            {
                "step": idx,
                "call_id": call_id,
                "tool": tool,
                "args_json": args_c,
                "response_json": resp_c,
                "expected_status": "ok",
                "fault": "Clean",
            }
        )
        obs_steps.append(
            {
                "step": idx,
                "call_id": call_id,
                "tool": tool,
                "args_json": args_c,
                "response_json": resp_c,
                "status": "ok",
                "http_status": 200,
                "latency_ms": 12 + idx * 3,
                "ack_received": True,
                "response_count": 1,
            }
        )

    cassette_id = "latchscribe_synthetic_handoff_000"
    return {
        "trace_id": cassette_id,
        "expected_class": "clean",
        "source": "synthetic_latchscribe_style",
        "replay_payload": {
            "cassette": {
                "version": SCHEMA_VERSION,
                "cassette_id": cassette_id,
                "seed": 20261228,
                "steps": cas_steps,
            },
            "observed": {
                "cassette_id": cassette_id,
                "steps": obs_steps,
            },
        },
    }


def make_synthetic_trace(idx: int, expected_class: str, rng: random.Random) -> dict[str, Any]:
    n_steps = 2 + (idx % 7)  # 2..8 steps per trace
    cassette_id = f"trace_{expected_class}_{idx:03d}"
    fault_step = rng.randrange(n_steps) if expected_class != "clean" else -1
    variant = idx % 3

    cas_steps = []
    obs_steps = []

    for s in range(n_steps):
        tool = TOOLS[(idx + s) % len(TOOLS)]
        call_id = f"{cassette_id}_step_{s}"
        args_obj = {
            "query": f"item_{idx}_{s}",
            "limit": 5 + (s % 4),
            "meta": {"attempt": 1, "trace": idx, "dry_run": True},
        }
        resp_obj = {
            "ok": True,
            "step": s,
            "tool": tool,
            "rows": [idx, s, (idx * 7 + s) % 97],
            "nested": {"checksum": (idx + 1) * (s + 3), "cached": (s % 2 == 0)},
        }

        args_c = canon_json(args_obj)
        resp_c = canon_json(resp_obj)

        # Default clean step values
        cas_fault: Any = "Clean"
        expected_status = "ok"

        obs_call_id = call_id
        obs_args = args_c
        obs_resp = resp_c
        obs_status = "ok"
        http_status = 200
        latency_ms = 8 + ((idx + s) % 45)
        ack_received = True
        response_count = 1

        if expected_class == "clean" and (idx % 4 == 0) and (s == 0):
            # Exercise canonical JSON equivalence on clean traces without false rejects
            obs_args = perturbed_json(args_obj, rng)
            obs_resp = perturbed_json(resp_obj, rng)

        if s == fault_step:
            expected_status = "fault"
            if expected_class == "lost_ack":
                cas_fault = "LostAck"
                ack_received = False
                obs_status = "lost_ack" if variant != 2 else "ok"
                http_status = 0
                latency_ms = 0
            elif expected_class == "timeout":
                cas_fault = {"Timeout": {"timeout_ms": 500}}
                if variant == 0:
                    obs_status = "timeout"
                    http_status = 504
                    latency_ms = 1200
                elif variant == 1:
                    obs_status = "ok"
                    http_status = 504
                    latency_ms = 900
                else:
                    obs_status = "ok"
                    http_status = 200
                    latency_ms = 31500
            elif expected_class == "rate_limit_429":
                cas_fault = {"RateLimit429": {"retry_after_ms": 750}}
                http_status = 429
                obs_status = "rate_limit_429" if variant != 2 else "ok"
                latency_ms = 750
            elif expected_class == "malformed_json":
                cas_fault = {"MalformedJson": {"truncate_at": 8}}
                obs_status = "malformed_json" if variant == 0 else "ok"
                if variant == 0:
                    obs_resp = resp_c[:8]
                elif variant == 1:
                    obs_resp = '{"ok":true,"val":NaN}'
                else:
                    obs_resp = '{"a":1,"\\u0061":2}'
            elif expected_class == "duplicate_response":
                cas_fault = {"DuplicateResponse": {"count": 2}}
                if variant == 0:
                    obs_status = "duplicate_response"
                    response_count = 2
                elif variant == 1:
                    obs_status = "ok"
                    response_count = 3
                else:
                    # Force duplicate call_id on step s > 0 (or step 1 if s == 0)
                    if s > 0:
                        obs_call_id = cas_steps[s - 1]["call_id"]
                        obs_status = "ok"
                        response_count = 1
                    else:
                        obs_status = "duplicate_response"
                        response_count = 2

        cas_steps.append(
            {
                "step": s,
                "call_id": call_id,
                "tool": tool,
                "args_json": args_c,
                "response_json": resp_c,
                "expected_status": expected_status,
                "fault": cas_fault,
            }
        )
        obs_steps.append(
            {
                "step": s,
                "call_id": obs_call_id,
                "tool": tool,
                "args_json": obs_args,
                "response_json": obs_resp,
                "status": obs_status,
                "http_status": http_status,
                "latency_ms": latency_ms,
                "ack_received": ack_received,
                "response_count": response_count,
            }
        )

    return {
        "trace_id": cassette_id,
        "expected_class": expected_class,
        "source": "synthetic",
        "replay_payload": {
            "cassette": {
                "version": SCHEMA_VERSION,
                "cassette_id": cassette_id,
                "seed": 20261228 + idx,
                "steps": cas_steps,
            },
            "observed": {
                "cassette_id": cassette_id,
                "steps": obs_steps,
            },
        },
    }


def generate_traces(seed: int = 20261228) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    traces: list[dict[str, Any]] = [make_latchscribe_synthetic_handoff()]

    # 250 clean total (1 LatchScribe-style + 249 synthetic) + 50 each of 5 fault classes = 500
    classes: list[str] = ["clean"] * 249
    for fc in FAULT_CLASSES:
        classes.extend([fc] * 50)
    assert len(classes) == 499

    rng.shuffle(classes)
    for idx, cls in enumerate(classes, start=1):
        traces.append(make_synthetic_trace(idx, cls, rng))
    return traces


def main() -> int:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    traces = generate_traces()
    with DEFAULT_OUT.open("w", encoding="utf-8") as fh:
        for tr in traces:
            fh.write(json.dumps(tr, separators=(",", ":")) + "\n")
    counts: dict[str, int] = {}
    for tr in traces:
        c = tr["expected_class"]
        counts[c] = counts.get(c, 0) + 1
    size_bytes = DEFAULT_OUT.stat().st_size
    print(f"Generated {len(traces)} traces -> {DEFAULT_OUT} ({size_bytes} bytes)")
    print("Class counts:", json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

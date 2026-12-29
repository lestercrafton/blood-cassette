#!/usr/bin/env python3
"""Run 3 fresh interleaved trials of 500-trace head-to-head benchmarks across Blood, Python, and Node."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_PATH = REPO_ROOT / "bench" / "fixtures" / "traces_500.jsonl"
RESULTS_DIR = REPO_ROOT / "bench" / "results"
BLOOD_BIN = REPO_ROOT / "cli" / "blood-cassette"
PY_BASELINE = REPO_ROOT / "bench" / "baseline.py"
NODE_BASELINE = REPO_ROOT / "bench" / "baseline.mjs"

WARMUP_TRACES = 5
TRIALS = 3

CSV_FIELDS = [
    "trial",
    "runtime",
    "mode",
    "trace_id",
    "expected_class",
    "verdict",
    "fault_detected",
    "fault_classes",
    "latency_ms",
    "cassette_bytes",
    "receipt_hash",
    "trial_wall_ms",
]


def load_traces() -> list[dict[str, Any]]:
    if not FIXTURES_PATH.is_file():
        raise FileNotFoundError(f"Missing fixture file: {FIXTURES_PATH}")
    rows: list[dict[str, Any]] = []
    with FIXTURES_PATH.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    return rows


def canonical_receipt_hash(receipt: dict[str, Any]) -> str:
    # Normalize receipt JSON deterministically across Blood, Python, and Node
    norm = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def run_oneshot_suite(
    runtime: str,
    cmd: list[str],
    traces: list[dict[str, Any]],
    oneshot_bytes: list[bytes],
    cassette_sizes: list[int],
    trial: int,
) -> list[dict[str, Any]]:
    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    for i in range(WARMUP_TRACES):
        subprocess.run(cmd, input=oneshot_bytes[i], capture_output=True, env=env, check=False)

    records: list[dict[str, Any]] = []
    t_suite_start = time.perf_counter_ns()
    for tr, payload, c_bytes in zip(traces, oneshot_bytes, cassette_sizes):
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, input=payload, capture_output=True, env=env, check=False)
        t1 = time.perf_counter_ns()
        latency_ms = (t1 - t0) / 1_000_000.0
        if proc.returncode not in (0, 1):
            raise RuntimeError(
                f"{runtime} oneshot failed rc={proc.returncode} trace={tr['trace_id']} "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
            )
        receipt = json.loads(proc.stdout.decode("utf-8"))
        fault_classes = receipt.get("fault_classes", [])
        records.append(
            {
                "trial": trial,
                "runtime": runtime,
                "mode": "oneshot",
                "trace_id": tr["trace_id"],
                "expected_class": tr["expected_class"],
                "verdict": receipt["verdict"],
                "fault_detected": int(receipt.get("faults_detected", 0) > 0),
                "fault_classes": "|".join(fault_classes),
                "latency_ms": f"{latency_ms:.6f}",
                "cassette_bytes": c_bytes,
                "receipt_hash": canonical_receipt_hash(receipt),
                "trial_wall_ms": "0",
            }
        )
    t_suite_end = time.perf_counter_ns()
    wall_ms = (t_suite_end - t_suite_start) / 1_000_000.0
    wall_str = f"{wall_ms:.6f}"
    for rec in records:
        rec["trial_wall_ms"] = wall_str
    return records


def run_session_suite(
    runtime: str,
    cmd: list[str],
    traces: list[dict[str, Any]],
    session_lines: list[bytes],
    cassette_sizes: list[int],
    trial: int,
) -> list[dict[str, Any]]:
    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for i in range(WARMUP_TRACES):
            proc.stdin.write(session_lines[i])
            proc.stdin.flush()
            warm_resp = proc.stdout.readline()
            if not warm_resp:
                raise RuntimeError(f"{runtime} session closed during warmup")

        records: list[dict[str, Any]] = []
        t_suite_start = time.perf_counter_ns()
        for tr, req_line, c_bytes in zip(traces, session_lines, cassette_sizes):
            t0 = time.perf_counter_ns()
            proc.stdin.write(req_line)
            proc.stdin.flush()
            resp_line = proc.stdout.readline()
            t1 = time.perf_counter_ns()
            if not resp_line:
                raise RuntimeError(f"{runtime} session EOF on trace={tr['trace_id']}")
            latency_ms = (t1 - t0) / 1_000_000.0
            envelope = json.loads(resp_line.decode("utf-8"))
            if "result" not in envelope:
                raise RuntimeError(f"{runtime} session error trace={tr['trace_id']}: {envelope}")
            receipt = envelope["result"]
            fault_classes = receipt.get("fault_classes", [])
            records.append(
                {
                    "trial": trial,
                    "runtime": runtime,
                    "mode": "session",
                    "trace_id": tr["trace_id"],
                    "expected_class": tr["expected_class"],
                    "verdict": receipt["verdict"],
                    "fault_detected": int(receipt.get("faults_detected", 0) > 0),
                    "fault_classes": "|".join(fault_classes),
                    "latency_ms": f"{latency_ms:.6f}",
                    "cassette_bytes": c_bytes,
                    "receipt_hash": canonical_receipt_hash(receipt),
                    "trial_wall_ms": "0",
                }
            )
        t_suite_end = time.perf_counter_ns()
        proc.stdin.close()
        rc = proc.wait(timeout=15)
        if rc != 0:
            stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise RuntimeError(f"{runtime} session exited {rc}: {stderr}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    wall_ms = (t_suite_end - t_suite_start) / 1_000_000.0
    wall_str = f"{wall_ms:.6f}"
    for rec in records:
        rec["trial_wall_ms"] = wall_str
    return records


def collect_environment() -> dict[str, Any]:
    def run_out(args: list[str]) -> str:
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=5)
            return p.stdout.strip()
        except Exception:
            return "unknown"

    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    blood_ver = subprocess.run(
        [os.environ.get("BLOOD_BIN", os.path.expanduser("~/.blood/bin/blood")), "--version"],
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()
    py_ver = run_out([sys.executable, "--version"])
    node_ver = run_out(["node", "--version"])
    cpu_brand = run_out(["sysctl", "-n", "machdep.cpu.brand_string"])
    ncpu = run_out(["sysctl", "-n", "hw.ncpu"])
    mem_bytes = run_out(["sysctl", "-n", "hw.memsize"])
    os_ver = run_out(["sw_vers", "-productVersion"])
    os_build = run_out(["sw_vers", "-buildVersion"])

    mem_gib = round(int(mem_bytes) / (1024 ** 3), 1) if mem_bytes.isdigit() else 0
    return {
        "hardware": cpu_brand or platform.machine(),
        "cpus": int(ncpu) if ncpu.isdigit() else os.cpu_count(),
        "memory_bytes": int(mem_bytes) if mem_bytes.isdigit() else 0,
        "memory_gib": mem_gib,
        "os": f"macOS {os_ver} ({os_build})",
        "runtimes": {
            "blood": blood_ver,
            "python": py_ver,
            "node": f"Node.js {node_ver}",
        },
        "warmup_traces": WARMUP_TRACES,
        "trials": TRIALS,
        "traces_per_trial": 500,
        "interleaved": True,
        "fixture": "bench/fixtures/traces_500.jsonl",
    }


def main() -> int:
    if not BLOOD_BIN.is_file():
        raise FileNotFoundError(f"Missing built Blood binary: {BLOOD_BIN}")

    traces = load_traces()
    if len(traces) != 500:
        raise ValueError(f"Expected 500 traces, found {len(traces)}")

    oneshot_bytes = [
        json.dumps(tr["replay_payload"], separators=(",", ":")).encode("utf-8")
        for tr in traces
    ]
    session_lines = [
        json.dumps({"op": "replay", **tr["replay_payload"]}, separators=(",", ":")).encode("utf-8") + b"\n"
        for tr in traces
    ]
    cassette_sizes = [
        len(json.dumps(tr["replay_payload"]["cassette"], separators=(",", ":")).encode("utf-8"))
        for tr in traces
    ]

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    for old_csv in RESULTS_DIR.glob("*.csv"):
        old_csv.unlink()

    env_meta = collect_environment()
    (RESULTS_DIR / "environment.json").write_text(
        json.dumps(env_meta, indent=2) + "\n", encoding="utf-8"
    )

    runners = {
        "blood": (
            [str(BLOOD_BIN), "replay"],
            [str(BLOOD_BIN), "--session"],
        ),
        "python": (
            [sys.executable, "-I", str(PY_BASELINE), "replay"],
            [sys.executable, "-I", str(PY_BASELINE), "--session"],
        ),
        "node": (
            ["node", str(NODE_BASELINE), "replay"],
            ["node", str(NODE_BASELINE), "--session"],
        ),
    }

    # Rotate runtime order across the 3 interleaved trials
    orders = [
        ("blood", "python", "node"),
        ("python", "node", "blood"),
        ("node", "blood", "python"),
    ]

    for trial in range(1, TRIALS + 1):
        trial_rows: list[dict[str, Any]] = []
        order = orders[(trial - 1) % len(orders)]
        print(f"=== Trial {trial}/{TRIALS} (order: {', '.join(order)}) ===", flush=True)
        for rt in order:
            oneshot_cmd, session_cmd = runners[rt]

            sess_rows = run_session_suite(rt, session_cmd, traces, session_lines, cassette_sizes, trial)
            trial_rows.extend(sess_rows)
            print(
                f"  [{rt}_session] wall={float(sess_rows[0]['trial_wall_ms']):.2f}ms "
                f"({500.0 / (float(sess_rows[0]['trial_wall_ms']) / 1000.0):.1f} traces/s)",
                flush=True,
            )

            one_rows = run_oneshot_suite(rt, oneshot_cmd, traces, oneshot_bytes, cassette_sizes, trial)
            trial_rows.extend(one_rows)
            print(
                f"  [{rt}_oneshot] wall={float(one_rows[0]['trial_wall_ms']):.2f}ms "
                f"({500.0 / (float(one_rows[0]['trial_wall_ms']) / 1000.0):.1f} traces/s)",
                flush=True,
            )

        out_csv = RESULTS_DIR / f"trial_{trial}.csv"
        with out_csv.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(trial_rows)
        print(f"Wrote {len(trial_rows)} rows -> {out_csv}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

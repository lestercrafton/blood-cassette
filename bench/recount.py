#!/usr/bin/env python3
"""Zero-dependency offline recount script reading ONLY bench/results/*.csv."""

from __future__ import annotations

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_ROOT / "bench" / "results"

FAULT_CLASSES = (
    "lost_ack",
    "timeout",
    "rate_limit_429",
    "malformed_json",
    "duplicate_response",
)

MODE_ORDER = (
    ("blood", "session"),
    ("blood", "oneshot"),
    ("python", "session"),
    ("python", "oneshot"),
    ("node", "session"),
    ("node", "oneshot"),
)


def percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * q
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def main() -> int:
    csv_files = sorted(RESULTS_DIR.glob("*.csv"))
    if not csv_files:
        print(f"ERROR: no CSV files found in {RESULTS_DIR}", file=sys.stderr)
        return 2

    env_path = RESULTS_DIR / "environment.json"
    if env_path.is_file():
        env_meta = json.loads(env_path.read_text(encoding="utf-8"))
        print("=== Benchmark Environment ===")
        print(f"Hardware: {env_meta.get('hardware')} ({env_meta.get('cpus')} CPUs, {env_meta.get('memory_gib')} GiB RAM)")
        print(f"OS:       {env_meta.get('os')}")
        rts = env_meta.get("runtimes", {})
        print(f"Runtimes: {rts.get('blood')} | {rts.get('python')} | {rts.get('node')}")
        print(
            f"Protocol: {env_meta.get('trials')} interleaved trials x {env_meta.get('traces_per_trial')} traces "
            f"(warmup={env_meta.get('warmup_traces')} traces)"
        )
        print()

    # Group rows by (runtime, mode, trial)
    grouped: dict[tuple[str, str, int], list[dict[str, str]]] = defaultdict(list)
    # Track receipt hashes across trials: (runtime, mode, trace_id) -> set of hashes
    trial_hashes: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    # Track cross-runtime hashes for same trace_id
    cross_hashes: dict[str, set[str]] = defaultdict(set)

    for csv_path in csv_files:
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                rt = row["runtime"]
                mode = row["mode"]
                trial = int(row["trial"])
                grouped[(rt, mode, trial)].append(row)
                trial_hashes[(rt, mode, row["trace_id"])].add(row["receipt_hash"])
                cross_hashes[row["trace_id"]].add(row["receipt_hash"])

    trials = sorted({t for (_, _, t) in grouped.keys()})
    print(f"Loaded {len(csv_files)} CSV file(s), trials={trials}")
    print()

    # Summary table
    header = (
        f"{'Runner':<16} {'Med-of-Med (ms)':>15} {'p50 (ms)':>10} {'p95 (ms)':>10} "
        f"{'p99 (ms)':>10} {'Throughput/s':>13} {'Cassette B (avg)':>16}"
    )
    print("=== Head-to-Head Summary (Median Across 3 Interleaved Trials) ===")
    print(header)
    print("-" * len(header))

    all_ok = True
    fault_stats: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0, 0])  # [caught, total]
    clean_stats: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])  # [false_reject, total]

    for rt, mode in MODE_ORDER:
        trial_meds: list[float] = []
        trial_p50s: list[float] = []
        trial_p95s: list[float] = []
        trial_p99s: list[float] = []
        trial_tputs: list[float] = []
        cassette_sizes: list[int] = []

        for t in trials:
            rows = grouped.get((rt, mode, t), [])
            if not rows:
                continue
            lats = sorted(float(r["latency_ms"]) for r in rows)
            med = statistics.median(lats)
            p50 = percentile(lats, 0.50)
            p95 = percentile(lats, 0.95)
            p99 = percentile(lats, 0.99)
            wall_ms = float(rows[0]["trial_wall_ms"])
            tput = (len(rows) / (wall_ms / 1000.0)) if wall_ms > 0.0 else 0.0
            trial_meds.append(med)
            trial_p50s.append(p50)
            trial_p95s.append(p95)
            trial_p99s.append(p99)
            trial_tputs.append(tput)

            for r in rows:
                cassette_sizes.append(int(r["cassette_bytes"]))
                exp = r["expected_class"]
                verdict = r["verdict"]
                f_classes = r["fault_classes"].split("|") if r["fault_classes"] else []
                if exp == "clean":
                    clean_stats[(rt, mode)][1] += 1
                    if verdict != "PASS":
                        clean_stats[(rt, mode)][0] += 1
                else:
                    fault_stats[(rt, mode, exp)][1] += 1
                    if verdict == "FAULT" and int(r["fault_detected"]) == 1 and exp in f_classes:
                        fault_stats[(rt, mode, exp)][0] += 1

        if not trial_meds:
            continue

        label = f"{rt}_{mode}"
        med_of_med = statistics.median(trial_meds)
        med_p50 = statistics.median(trial_p50s)
        med_p95 = statistics.median(trial_p95s)
        med_p99 = statistics.median(trial_p99s)
        med_tput = statistics.median(trial_tputs)
        avg_bytes = statistics.mean(cassette_sizes)
        print(
            f"{label:<16} {med_of_med:>15.4f} {med_p50:>10.4f} {med_p95:>10.4f} "
            f"{med_p99:>10.4f} {med_tput:>13.1f} {avg_bytes:>16.1f}"
        )

    print()
    print("=== Determinism Check ===")
    within_mismatches = sum(1 for hashes in trial_hashes.values() if len(hashes) != 1)
    cross_mismatches = sum(1 for hashes in cross_hashes.values() if len(hashes) != 1)
    total_within = len(trial_hashes)
    total_cross = len(cross_hashes)
    within_pct = 100.0 * (total_within - within_mismatches) / total_within if total_within else 0.0
    cross_pct = 100.0 * (total_cross - cross_mismatches) / total_cross if total_cross else 0.0
    print(f"Within-runner determinism (all 3 trials match): {total_within - within_mismatches}/{total_within} ({within_pct:.2f}%)")
    print(f"Cross-runtime receipt parity (Blood==Py==Node): {total_cross - cross_mismatches}/{total_cross} ({cross_pct:.2f}%)")
    if within_mismatches > 0 or cross_mismatches > 0:
        all_ok = False

    print()
    print("=== Fault-Injection Catch Rate & Clean False-Rejection Rate ===")
    for rt, mode in MODE_ORDER:
        label = f"{rt}_{mode}"
        false_rej, clean_tot = clean_stats[(rt, mode)]
        clean_frr = (100.0 * false_rej / clean_tot) if clean_tot else 0.0
        parts = []
        for fc in FAULT_CLASSES:
            caught, tot = fault_stats[(rt, mode, fc)]
            rate = (100.0 * caught / tot) if tot else 0.0
            parts.append(f"{fc}={caught}/{tot}({rate:.0f}%)")
            if caught != tot or tot == 0:
                all_ok = False
        if false_rej != 0 or clean_tot == 0:
            all_ok = False
        print(f"{label:<16} clean_false_reject={false_rej}/{clean_tot} ({clean_frr:.2f}%) | " + " ".join(parts))

    if not all_ok:
        print("\nRECOUNT FAILED: invariant violation detected!", file=sys.stderr)
        return 1
    print("\nRECOUNT PASSED: 100% fault catch rate, 0% clean false rejection, 100% determinism.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

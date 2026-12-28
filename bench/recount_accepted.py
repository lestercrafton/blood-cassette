#!/usr/bin/env python3
"""Zero-dependency offline recount script for bench/results/accepted/*.csv."""

from __future__ import annotations

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ACCEPTED_DIR = REPO_ROOT / "bench" / "results" / "accepted"

FAULT_CLASSES = (
    "lost_ack",
    "timeout",
    "rate_limit_429",
    "malformed_json",
    "duplicate_response",
)

DRIFT_CLASSES = (
    "missing_step",
    "extra_step",
    "order_mismatch",
    "tool_mismatch",
    "args_mismatch",
)

MODE_ORDER = (
    ("blood", "session"),
    ("node", "session"),
    ("python", "session"),
    ("blood", "oneshot"),
    ("python", "oneshot"),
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


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def main() -> int:
    env_path = ACCEPTED_DIR / "environment.json"
    if not env_path.is_file():
        print(f"ERROR: missing {env_path}", file=sys.stderr)
        return 2
    env = json.loads(env_path.read_text(encoding="utf-8"))
    all_ok = True

    print("=== Accepted External Benchmarks Environment ===")
    print(f"Hardware: {env['hardware']} ({env['cpus']} CPUs, {env['memory_gib']} GiB RAM)")
    print(f"OS:       {env['os']}")
    rts = env["runtimes"]
    print(f"Runtimes: {rts['blood']} | {rts['python']} | {rts['node']}")
    print("Upstreams:")
    for key, info in env["upstreams"].items():
        print(f"  - {key}: {info['repo']} @ {info['commit']} ({info['license']})")
    print()

    # Suite A: JSONTestSuite
    jts_rows = read_csv(ACCEPTED_DIR / "json_testsuite.csv")
    parsers = ("blood_json_guard", "blood_cassette_skill", "mcp_stdio", "python_stdlib", "node_v8")
    print("=== Suite A1: nst/JSONTestSuite (RFC 8259 Conformance) ===")
    print(f"{'Parser':<22} {'y_* acc':>10} {'n_* rej':>10} {'i_* acc/rej':>13} {'xform acc/rej':>15} {'crashes':>8}")
    print("-" * 82)
    for p in parsers:
        y_acc = sum(1 for r in jts_rows if r["category"] == "y" and r[p] == "accept")
        y_tot = sum(1 for r in jts_rows if r["category"] == "y")
        n_rej = sum(1 for r in jts_rows if r["category"] == "n" and r[p] == "reject")
        n_tot = sum(1 for r in jts_rows if r["category"] == "n")
        i_acc = sum(1 for r in jts_rows if r["category"] == "i" and r[p] == "accept")
        i_rej = sum(1 for r in jts_rows if r["category"] == "i" and r[p] == "reject")
        t_acc = sum(1 for r in jts_rows if r["category"] == "transform" and r[p] == "accept")
        t_rej = sum(1 for r in jts_rows if r["category"] == "transform" and r[p] == "reject")
        crashes = sum(1 for r in jts_rows if r[p] == "crash")
        print(f"{p:<22} {f'{y_acc}/{y_tot}':>10} {f'{n_rej}/{n_tot}':>10} {f'{i_acc}/{i_rej}':>13} {f'{t_acc}/{t_rej}':>15} {crashes:>8}")
        if crashes > 0:
            all_ok = False
    y_rej_blood = [r["filename"] for r in jts_rows if r["category"] == "y" and r["blood_json_guard"] != "accept"]
    n_acc_blood = [r["filename"] for r in jts_rows if r["category"] == "n" and r["blood_json_guard"] != "reject"]
    parity_bms = sum(
        1 for r in jts_rows
        if r["blood_json_guard"] == r["blood_cassette_skill"] == r["mcp_stdio"]
    )
    print(f"blood_json_guard y_* rejected (strict dup-key): {y_rej_blood}")
    print(f"blood_json_guard n_* accepted: {n_acc_blood}")
    print(f"Blood==Skill==MCP JTS decision parity: {parity_bms}/{len(jts_rows)} ({100.0 * parity_bms / len(jts_rows):.2f}%)")
    if n_acc_blood or parity_bms != len(jts_rows):
        all_ok = False
    print()

    # Suite A2: Interop differential
    diff_rows = read_csv(ACCEPTED_DIR / "json_interop_differential.csv")
    print("=== Suite A2: JSON Security & Interoperability Differential ===")
    hdr = f"{'Case ID':<24} {'guard':>7} {'stockB':>7} {'skill':>7} {'mcp':>7} {'py':>7} {'node':>7}"
    print(hdr)
    print("-" * len(hdr))
    for r in diff_rows:
        print(
            f"{r['case_id']:<24} {r['blood_json_guard']:>7} {r['blood_stock_decode']:>7} "
            f"{r['blood_cassette_skill']:>7} {r['mcp_stdio']:>7} {r['python_stdlib']:>7} {r['node_v8']:>7}"
        )
    print()

    # Suite B: RFC 8785 JCS
    jcs_rows = read_csv(ACCEPTED_DIR / "rfc8785_jcs.csv")
    jcs_meta = env.get("suites", {}).get("rfc8785_jcs", {})
    print("=== Suite B: RFC 8785 (JCS) Official Test Vectors ===")
    for impl in ("blood_json_guard", "blood_cassette_skill"):
        sub = [r for r in jcs_rows if r["implementation"] == impl]
        parsed = sum(1 for r in sub if r["parse_ok"] == "true")
        idem = sum(1 for r in sub if r["idempotent"] == "true")
        exact = sum(1 for r in sub if r["rfc8785_exact_match"] == "true")
        print(f"  {impl:<22} parse={parsed}/{len(sub)} idempotent={idem}/{len(sub)} exact_rfc8785={exact}/{len(sub)}")
        if parsed != len(sub) or idem != len(sub) or exact != len(sub):
            all_ok = False
        for r in sub:
            status = "EXACT" if r["rfc8785_exact_match"] == "true" else f"DIFF({r['divergence_reason']})"
            print(f"    - {r['vector']:<16} {status} (got={r['got_bytes_len']}B exp={r['expected_bytes_len']}B)")
    if "es6_numbers_total" in jcs_meta:
        tot = jcs_meta["es6_numbers_total"]
        bm = jcs_meta["es6_numbers_blood_match"]
        sm = jcs_meta["es6_numbers_skill_match"]
        print(f"  ES6 boundary numbers vs V8: blood={bm}/{tot} skill={sm}/{tot}")
        if bm != tot or sm != tot:
            all_ok = False
    print()

    # Suite C: tau-bench correctness + timing
    tau_meta = env["suites"]["tau_bench"]
    corr_rows = read_csv(ACCEPTED_DIR / "tau_bench_correctness.csv")
    clean_corr = [r for r in corr_rows if r["expected_class"] == "clean"]
    clean_fr = sum(1 for r in clean_corr if r["blood_verdict"] != "PASS" or r["skill_verdict"] != "PASS")
    verdict_match = sum(1 for r in corr_rows if r["verdict_parity_all4"] == "1")
    receipt_match = sum(1 for r in corr_rows if r["receipt_parity_b_p_n"] == "1")

    print("=== Suite C1: sierra-research/tau-bench Correctness & Parity ===")
    print(
        f"Tasks: {tau_meta['airline_tasks']} airline + {tau_meta['retail_tasks']} retail = "
        f"{tau_meta['total_tasks']} ({tau_meta['total_actions']} actions, {tau_meta['zero_action_tasks']} zero-action)"
    )
    print(f"Total evaluated traces (clean + 5 faults + 5 drifts): {len(corr_rows)}")
    print(f"Clean false rejects (blood & skill): {clean_fr}/{len(clean_corr)} ({100.0 * clean_fr / len(clean_corr):.2f}%)")
    if clean_fr != 0:
        all_ok = False
    print("Fault catch rates (blood / python / node / skill):")
    for fc in FAULT_CLASSES:
        sub = [r for r in corr_rows if r["expected_class"] == fc]
        caught_b = sum(1 for r in sub if r["blood_verdict"] == "FAULT" and fc in r["blood_fault_classes"].split("|"))
        caught_s = sum(1 for r in sub if r["skill_verdict"] == "FAULT" and fc in r["skill_fault_classes"].split("|"))
        print(f"  - {fc:<20} blood={caught_b}/{len(sub)} skill={caught_s}/{len(sub)}")
        if caught_b != len(sub) or caught_s != len(sub):
            all_ok = False
    print("Drift catch rates (blood / python / node / skill):")
    for dc in DRIFT_CLASSES:
        sub = [r for r in corr_rows if r["expected_class"] == dc]
        caught_b = sum(1 for r in sub if r["blood_verdict"] == "FAIL" and dc in r["blood_diff_kinds"].split("|"))
        caught_s = sum(1 for r in sub if r["skill_verdict"] == "FAIL" and dc in r["skill_diff_kinds"].split("|"))
        print(f"  - {dc:<20} blood={caught_b}/{len(sub)} skill={caught_s}/{len(sub)}")
        if caught_b != len(sub) or caught_s != len(sub):
            all_ok = False
    print(f"Verdict parity (Blood==Py==Node==Skill): {verdict_match}/{len(corr_rows)} ({100.0 * verdict_match / len(corr_rows):.2f}%)")
    print(f"Receipt SHA-256 parity (Blood==Py==Node): {receipt_match}/{len(corr_rows)} ({100.0 * receipt_match / len(corr_rows):.2f}%)")
    print(f"MCP stdio tau-bench tool checks: {tau_meta['mcp_tau_bench_passed']}/{tau_meta['mcp_tau_bench_total']}")
    if verdict_match != len(corr_rows) or receipt_match != len(corr_rows) or tau_meta["mcp_tau_bench_passed"] != tau_meta["mcp_tau_bench_total"]:
        all_ok = False
    print()

    # Timing trials
    grouped: dict[tuple[str, str, int], list[dict[str, str]]] = defaultdict(list)
    within_hashes: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    cross_hashes: dict[str, set[str]] = defaultdict(set)
    for csv_path in sorted(ACCEPTED_DIR.glob("tau_bench_trial_*.csv")):
        for r in read_csv(csv_path):
            key = (r["runtime"], r["mode"], int(r["trial"]))
            grouped[key].append(r)
            within_hashes[(r["runtime"], r["mode"], r["trace_id"])].add(r["receipt_hash"])
            if r["mode"] == "session":
                cross_hashes[r["trace_id"]].add(r["receipt_hash"])

    trials = sorted({t for (_, _, t) in grouped})
    print(f"=== Suite C2: tau-bench Latency & Throughput ({len(trials)} Interleaved Trials) ===")
    hdr = f"{'Runner':<16} {'N/trial':>8} {'Med (ms)':>10} {'p95 (ms)':>10} {'p99 (ms)':>10} {'Traces/s':>10} {'Cas B avg':>10}"
    print(hdr)
    print("-" * len(hdr))
    for rt, mode in MODE_ORDER:
        meds, p95s, p99s, tputs, sizes = [], [], [], [], []
        n_rows = 0
        for t in trials:
            rows = grouped.get((rt, mode, t), [])
            if not rows:
                continue
            n_rows = len(rows)
            lats = sorted(float(r["latency_ms"]) for r in rows)
            wall_ms = float(rows[0]["trial_wall_ms"])
            meds.append(statistics.median(lats))
            p95s.append(percentile(lats, 0.95))
            p99s.append(percentile(lats, 0.99))
            tputs.append(len(rows) / (wall_ms / 1000.0) if wall_ms > 0 else 0.0)
            sizes.extend(int(r["cassette_bytes"]) for r in rows)
        if not meds:
            continue
        print(
            f"{f'{rt}_{mode}':<16} {n_rows:>8} {statistics.median(meds):>10.4f} {statistics.median(p95s):>10.4f} "
            f"{statistics.median(p99s):>10.4f} {statistics.median(tputs):>10.1f} {statistics.mean(sizes):>10.1f}"
        )

    w_mis = sum(1 for s in within_hashes.values() if len(s) != 1)
    c_mis = sum(1 for s in cross_hashes.values() if len(s) != 1)
    print(f"Within-runner determinism: {len(within_hashes) - w_mis}/{len(within_hashes)}")
    print(f"Cross-runtime session hash parity: {len(cross_hashes) - c_mis}/{len(cross_hashes)}")
    if w_mis > 0 or c_mis > 0:
        all_ok = False
    print()

    # Suite D: twitter.json
    tw_grouped: dict[tuple[str, int], list[dict[str, str]]] = defaultdict(list)
    tw_idem_fail = 0
    tw_bytes = 0
    for csv_path in sorted(ACCEPTED_DIR.glob("twitter_json_trial_*.csv")):
        for r in read_csv(csv_path):
            tw_grouped[(r["runner"], int(r["trial"]))].append(r)
            tw_bytes = int(r["payload_bytes"])
            if r["idempotent"] != "true":
                tw_idem_fail += 1
    tw_trials = sorted({t for (_, t) in tw_grouped})
    tw_runners = (
        "blood_validate",
        "node_parse_nonstrict",
        "python_strict_validate",
        "blood_canonicalize",
        "node_canonicalize",
        "python_strict_canonicalize",
    )
    print(f"=== Suite D: nativejson-benchmark twitter.json ({tw_bytes:,} B, {len(tw_trials)} Trials x 50 Iters) ===")
    hdr = f"{'Runner':<28} {'Strict':>7} {'Med (ms)':>10} {'p95 (ms)':>10} {'MB/s':>10}"
    print(hdr)
    print("-" * len(hdr))
    for runner in tw_runners:
        meds, p95s, mbs = [], [], []
        strict_lbl = "?"
        for t in tw_trials:
            rows = tw_grouped.get((runner, t), [])
            if not rows:
                continue
            strict_lbl = "yes" if rows[0]["strict"] == "true" else "NO"
            lats = sorted(float(r["latency_ms"]) for r in rows)
            med = statistics.median(lats)
            meds.append(med)
            p95s.append(percentile(lats, 0.95))
            mbs.append((tw_bytes / (1024 * 1024)) / (med / 1000.0) if med > 0 else 0.0)
        if not meds:
            continue
        print(f"{runner:<28} {strict_lbl:>7} {statistics.median(meds):>10.4f} {statistics.median(p95s):>10.4f} {statistics.median(mbs):>10.1f}")
    print(f"Canonicalization idempotency failures: {tw_idem_fail}")
    if tw_idem_fail > 0:
        all_ok = False

    if not all_ok:
        print("\nACCEPTED RECOUNT FAILED: invariant violation detected!", file=sys.stderr)
        return 1
    print("\nACCEPTED RECOUNT PASSED: all invariants verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

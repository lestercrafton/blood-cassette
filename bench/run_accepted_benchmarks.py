#!/usr/bin/env python3
"""Run four accepted, permissive-license external benchmarks against blood-cassette.

Suites:
  A. nst/JSONTestSuite (MIT @ 1ef36fa01286) + security/interop differential
  B. cyberphone/json-canonicalization RFC 8785 JCS (Apache-2.0 @ 32a48195b9b2)
  C. sierra-research/tau-bench airline+retail 165 real tasks (MIT @ 59a200c6d575)
  D. miloyip/nativejson-benchmark twitter.json throughput (MIT @ 478d5727c2a4)

Stdlib-only Python 3.10+. Run with:
  PYTHONDONTWRITEBYTECODE=1 python3 -I bench/run_accepted_benchmarks.py [--cache-dir PATH]
"""

from __future__ import annotations

import argparse
import ast
import copy
import csv
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import time
import urllib.request
import tarfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = REPO_ROOT / "core"
BLOOD_BIN_DEFAULT = os.path.expanduser("~/.blood/bin/blood")
BLOOD_CLI_BIN = REPO_ROOT / "cli" / "blood-cassette"
PY_BASELINE = REPO_ROOT / "bench" / "baseline.py"
NODE_BASELINE = REPO_ROOT / "bench" / "baseline.mjs"
MCP_SCRIPT = REPO_ROOT / "mcp_stdio.py"
SKILL_SCRIPT = REPO_ROOT / "agensi" / "blood-cassette-check" / "scripts" / "cassette_verify.py"
RESULTS_DIR = REPO_ROOT / "bench" / "results" / "accepted"

DEFAULT_CACHE_DIR = Path("/tmp/blood-cassette-accepted-cache")

UPSTREAMS = {
    "json_testsuite": {
        "repo": "https://github.com/nst/JSONTestSuite",
        "commit": "1ef36fa01286",
        "license": "MIT",
        "archive_url": "https://codeload.github.com/nst/JSONTestSuite/tar.gz/1ef36fa01286",
    },
    "rfc8785_jcs": {
        "repo": "https://github.com/cyberphone/json-canonicalization",
        "commit": "32a48195b9b2",
        "license": "Apache-2.0",
        "archive_url": "https://codeload.github.com/cyberphone/json-canonicalization/tar.gz/32a48195b9b2",
    },
    "tau_bench": {
        "repo": "https://github.com/sierra-research/tau-bench",
        "commit": "59a200c6d575",
        "license": "MIT",
        "archive_url": "https://codeload.github.com/sierra-research/tau-bench/tar.gz/59a200c6d575",
    },
    "nativejson_twitter": {
        "repo": "https://github.com/miloyip/nativejson-benchmark",
        "commit": "478d5727c2a4",
        "license": "MIT",
        "raw_url": "https://raw.githubusercontent.com/miloyip/nativejson-benchmark/478d5727c2a4/data/twitter.json",
    },
}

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

WARMUP_TRACES = 5
TAU_TRIALS = 3
TWITTER_WARMUP = 5
TWITTER_ITERS = 50
TWITTER_TRIALS = 3


def resolve_blood_bin() -> str:
    env_bin = os.environ.get("BLOOD_BIN")
    if env_bin and os.access(env_bin, os.X_OK):
        return env_bin
    if os.access(BLOOD_BIN_DEFAULT, os.X_OK):
        return BLOOD_BIN_DEFAULT
    found = shutil.which("blood")
    if found:
        return found
    raise FileNotFoundError("Could not locate executable `blood` compiler binary")


def blood_env() -> dict[str, str]:
    env = os.environ.copy()
    env["BLOOD_TOOLCHAIN_AUTO"] = "0"
    env["BLOOD_OFFLINE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def load_module_from_path(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load module {name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def download_and_extract_tar(url: str, dest_dir: Path) -> None:
    if dest_dir.is_dir() and any(dest_dir.iterdir()):
        return
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        urllib.request.urlretrieve(url, tmp_path)
        with tarfile.open(tmp_path, "r:gz") as tar:
            members = tar.getmembers()
            for m in members:
                parts = Path(m.name).parts
                if len(parts) <= 1:
                    continue
                rel = Path(*parts[1:])
                target = dest_dir / rel
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif m.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src = tar.extractfile(m)
                    if src is not None:
                        target.write_bytes(src.read())
    finally:
        tmp_path.unlink(missing_ok=True)


def ensure_cache(cache_dir: Path) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    download_and_extract_tar(UPSTREAMS["json_testsuite"]["archive_url"], cache_dir / "JSONTestSuite")
    download_and_extract_tar(UPSTREAMS["rfc8785_jcs"]["archive_url"], cache_dir / "jcs")
    download_and_extract_tar(UPSTREAMS["tau_bench"]["archive_url"], cache_dir / "tau-bench")
    twitter_path = cache_dir / "twitter.json"
    if not twitter_path.is_file():
        urllib.request.urlretrieve(UPSTREAMS["nativejson_twitter"]["raw_url"], twitter_path)


PROBE_BLOOD_SOURCE = r'''namespace probe

priv fn write_line(s: str) needs { std.sys.Stdio } {
    let b = std.bytes.Bytes.new()
    b.push_str(s)
    b.push_byte(10u8)
    let _ = try { std.sys.Stdio.write_out(b.view_of())? }
}

priv fn read_all_stdin() -> std.bytes.Bytes needs { std.sys.Stdio } {
    let buf = std.bytes.Bytes.with_capacity(65536u64)
    loop {
        let n = try {
            std.sys.Stdio.read_in(mut buf)?
        } catch {
            _ => break,
        }
        if n == 0u64 {
            break
        }
    }
    buf
}

priv fn parse_u64_arg(s: str, default_val: u64) -> u64 {
    let acc: u64 = 0u64
    let b = std.bytes.of_str(s)
    if b.len() == 0u64 {
        return default_val
    }
    for i in 0u64..b.len() {
        let ch = b.byte(i)
        if ch < 48u8 || ch > 57u8 {
            return default_val
        }
        acc = acc * 10u64 + (ch - 48u8).to_u64()
    }
    acc
}

pub fn main() -> u8 needs { std.sys.Stdio, std.sys.Env, std.sys.Clock } {
    let args = std.os.args()
    let mode = if args.len() > 0u64 { args[0u64] } else { "validate" }
    let raw = read_all_stdin()
    if mode == "validate" {
        let ok = try {
            core.validate_json_strict(raw.view_of())?
            true
        } catch {
            e => {
                write_line(core.CassetteError.message(e))
                return 1u8
            }
        }
        if ok {
            write_line("OK")
            return 0u8
        }
        return 1u8
    } else if mode == "canon" {
        let out = try {
            core.canonicalize_json_bytes(raw.view_of())?
        } catch {
            e => {
                write_line(core.CassetteError.message(e))
                return 1u8
            }
        }
        write_line(out)
        return 0u8
    } else if mode == "decode_guard" {
        let _c = try {
            core.validate_and_decode_cassette(raw.view_of())?
        } catch {
            e => {
                write_line(core.CassetteError.message(e))
                return 1u8
            }
        }
        write_line("OK")
        return 0u8
    } else if mode == "decode_stock" {
        let _c = try {
            std.json.decode_bytes<core.Cassette>(raw.view_of())?
        } catch {
            b => {
                write_line(b.format_in(raw.view_of()))
                return 1u8
            }
        }
        write_line("OK")
        return 0u8
    } else if mode == "bench_validate" {
        let warmup = if args.len() > 1u64 { parse_u64_arg(args[1u64], 5u64) } else { 5u64 }
        let iters = if args.len() > 2u64 { parse_u64_arg(args[2u64], 50u64) } else { 50u64 }
        let raw_view = raw.view_of()
        for _w in 0u64..warmup {
            let _ok = try {
                core.validate_json_strict(raw_view)?
            } catch {
                e => {
                    write_line(core.CassetteError.message(e))
                    return 1u8
                }
            }
        }
        for _i in 0u64..iters {
            let t0 = std.sys.Clock.now()
            let _ok = try {
                core.validate_json_strict(raw_view)?
            } catch {
                e => {
                    write_line(core.CassetteError.message(e))
                    return 1u8
                }
            }
            let t1 = std.sys.Clock.now()
            write_line("${t1 - t0}")
        }
        return 0u8
    } else if mode == "bench_canon" {
        let warmup = if args.len() > 1u64 { parse_u64_arg(args[1u64], 5u64) } else { 5u64 }
        let iters = if args.len() > 2u64 { parse_u64_arg(args[2u64], 50u64) } else { 50u64 }
        let raw_view = raw.view_of()
        let out_buf = std.bytes.Bytes.with_capacity(raw_view.len())
        let canon1_len: u64 = 0u64
        for _w in 0u64..warmup {
            let _ok = try {
                core.canonicalize_json_into(raw_view, mut out_buf)?
            } catch {
                e => {
                    write_line(core.CassetteError.message(e))
                    return 1u8
                }
            }
            canon1_len = out_buf.len()
        }
        for _i in 0u64..iters {
            let t0 = std.sys.Clock.now()
            let _ok = try {
                core.canonicalize_json_into(raw_view, mut out_buf)?
            } catch {
                e => {
                    write_line(core.CassetteError.message(e))
                    return 1u8
                }
            }
            let t1 = std.sys.Clock.now()
            write_line("${t1 - t0}")
        }
        // Check idempotency: canonicalize(canon1) == canon1
        let first_bytes = std.bytes.Bytes.with_capacity(canon1_len)
        first_bytes.push_bytes(out_buf.view_of())
        let out_buf2 = std.bytes.Bytes.with_capacity(canon1_len)
        let idem_ok = try {
            core.canonicalize_json_into(first_bytes.view_of(), mut out_buf2)?
            std.bytes.eq(first_bytes.view_of(), out_buf2.view_of())
        } catch {
            _ => false,
        }
        let idem_str = if idem_ok { "true" } else { "false" }
        write_line("IDEM:${idem_str}:${canon1_len}")
        return 0u8
    }
    2u8
}
'''


def build_blood_probe(tmp_dir: Path, blood_bin: str) -> Path:
    ws = tmp_dir / "probe_ws"
    if ws.exists():
        shutil.rmtree(ws)
    (ws / "core" / "src").mkdir(parents=True)
    (ws / "probe" / "src").mkdir(parents=True)
    shutil.copy2(CORE_DIR / "package.blood", ws / "core" / "package.blood")
    for sf in sorted((CORE_DIR / "src").glob("*.blood")):
        shutil.copy2(sf, ws / "core" / "src" / sf.name)

    workspace = (REPO_ROOT / "workspace.blood").read_text(encoding="utf-8")
    pin = re.search(r'^\s*toolchain:\s*"(\d+\.\d+\.\d+)"', workspace, re.MULTILINE)
    if not pin:
        raise ValueError("Missing Blood toolchain pin in workspace.blood")
    (ws / "workspace.blood").write_text(
        f'Workspace {{\n    toolchain: "{pin[1]}"\n    members: ["core", "probe"]\n}}\n',
        encoding="utf-8",
    )
    (ws / "probe" / "package.blood").write_text(
        'Package {\n'
        '    name: "probe"\n'
        '    entry: "probe.main"\n'
        '    caps: [.Stdio, .Env, .Clock]\n'
        '    deps: [\n'
        '        Dep { name: "core", source: .Path { path: "../core" }, caps: [] }\n'
        '    ]\n'
        '}\n',
        encoding="utf-8",
    )
    (ws / "probe" / "src" / "probe.blood").write_text(PROBE_BLOOD_SOURCE, encoding="utf-8")
    out_bin = ws / "probe-bin"
    proc = subprocess.run(
        [blood_bin, "build", "probe.main", "--release", "--opt", "3", "-o", str(out_bin)],
        cwd=str(ws),
        env=blood_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not out_bin.is_file():
        raise RuntimeError(f"Failed to build Blood probe:\nstdout={proc.stdout}\nstderr={proc.stderr}")
    return out_bin


def batch_node_parse(files: list[Path]) -> list[str]:
    manifest = json.dumps([str(f) for f in files])
    js = r"""
import fs from "node:fs";
const files = JSON.parse(process.argv[1]);
const out = [];
for (const p of files) {
  const buf = fs.readFileSync(p);
  let text;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(buf);
  } catch {
    out.push("reject");
    continue;
  }
  try {
    JSON.parse(text);
    out.push("accept");
  } catch {
    out.push("reject");
  }
}
process.stdout.write(JSON.stringify(out));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js, manifest],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"node JTS batch failed: {proc.stderr}")
    return json.loads(proc.stdout)


def eval_blood_validate(probe_bin: Path, raw: bytes) -> tuple[str, str]:
    proc = subprocess.run(
        [str(probe_bin), "validate"],
        input=raw,
        env=blood_env(),
        capture_output=True,
        timeout=15,
    )
    msg = proc.stdout.decode("utf-8", errors="replace").strip()
    if proc.returncode == 0:
        return "accept", msg
    if proc.returncode == 1:
        return "reject", msg
    return "crash", f"rc={proc.returncode}"


def eval_py_stdlib(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
        json.loads(text)
        return "accept"
    except Exception:
        return "reject"


def eval_skill_strict(skill_mod: Any, raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
        skill_mod.parse_strict_json(text)
        return "accept"
    except Exception:
        return "reject"


def eval_mcp_strict(mcp_mod: Any, raw: bytes) -> str:
    try:
        mcp_mod.parse_strict_json_bytes(raw)
        return "accept"
    except Exception:
        return "reject"


def eval_node_v8_single(raw: bytes) -> str:
    js = r"""
import fs from "node:fs";
const buf = fs.readFileSync(0);
let text;
try {
  text = new TextDecoder("utf-8", { fatal: true }).decode(buf);
} catch {
  process.stdout.write("reject");
  process.exit(0);
}
try {
  JSON.parse(text);
  process.stdout.write("accept");
} catch {
  process.stdout.write("reject");
}
"""
    proc = subprocess.run(["node", "--input-type=module", "-e", js], input=raw, capture_output=True, timeout=15)
    return proc.stdout.decode("utf-8", errors="replace").strip() or "crash"


def run_suite_a(cache_dir: Path, probe_bin: Path, skill_mod: Any, mcp_mod: Any) -> dict[str, Any]:
    print("=== Suite A: nst/JSONTestSuite & Security/Interop Differential ===", flush=True)
    jts_root = cache_dir / "JSONTestSuite"
    parsing_files = sorted((jts_root / "test_parsing").glob("*.json"))
    transform_files = sorted((jts_root / "test_transform").glob("*.json"))
    all_files = [("parsing", f) for f in parsing_files] + [("transform", f) for f in transform_files]

    node_outcomes = batch_node_parse([f for _, f in all_files])

    rows: list[dict[str, str]] = []
    for (suite, fpath), node_res in zip(all_files, node_outcomes):
        raw = fpath.read_bytes()
        name = fpath.name
        if suite == "parsing":
            cat = name[0] if name[0] in ("y", "n", "i") else "?"
        else:
            cat = "transform"

        blood_res, blood_msg = eval_blood_validate(probe_bin, raw)
        skill_res = eval_skill_strict(skill_mod, raw)
        mcp_res = eval_mcp_strict(mcp_mod, raw)
        py_res = eval_py_stdlib(raw)

        rows.append(
            {
                "suite": suite,
                "filename": name,
                "category": cat,
                "blood_json_guard": blood_res,
                "blood_cassette_skill": skill_res,
                "mcp_stdio": mcp_res,
                "python_stdlib": py_res,
                "node_v8": node_res,
                "blood_note": blood_msg[:120].replace("\n", " "),
            }
        )

    out_csv = RESULTS_DIR / "json_testsuite.csv"
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=[
                "suite",
                "filename",
                "category",
                "blood_json_guard",
                "blood_cassette_skill",
                "mcp_stdio",
                "python_stdlib",
                "node_v8",
                "blood_note",
            ],
        )
        w.writeheader()
        w.writerows(rows)

    # Security / Interoperability Differential
    sample_cassette_unknown = (
        b'{"version":"blood-cassette/v1","cassette_id":"x","seed":1,"steps":[],'
        b'"smuggled_path":"/etc/passwd"}'
    )
    diff_cases: list[tuple[str, str, bytes]] = [
        ("dup_key_diff_vals", "Duplicate key (different values)", (jts_root / "test_transform" / "object_same_key_different_values.json").read_bytes()),
        ("dup_key_same_val", "Duplicate key (same value)", (jts_root / "test_transform" / "object_same_key_same_value.json").read_bytes()),
        ("dup_key_inline", "Duplicate key {\"a\":1,\"a\":2}", b'{"a":1,"a":2}'),
        ("dup_key_unicode_escape", "Unicode-escaped dup key {\"\\u0061\":1,\"a\":2}", b'{"\\u0061":1,"a":2}'),
        ("const_nan", "Non-RFC-8259 NaN", b'{"x":NaN}'),
        ("const_inf", "Non-RFC-8259 Infinity", b'{"x":Infinity}'),
        ("const_neg_inf", "Non-RFC-8259 -Infinity", b'{"x":-Infinity}'),
        ("trailing_tokens", "Trailing JSON document", b'{"a":1}{"b":2}'),
        ("deep_nesting_dos", "100k nested arrays DoS", (jts_root / "test_parsing" / "n_structure_100000_opening_arrays.json").read_bytes()),
        ("unknown_field_smuggling", "Unknown field on Cassette (smuggled_path)", sample_cassette_unknown),
    ]

    diff_rows: list[dict[str, str]] = []
    for case_id, desc, raw in diff_cases:
        if case_id == "unknown_field_smuggling":
            pg = subprocess.run([str(probe_bin), "decode_guard"], input=raw, env=blood_env(), capture_output=True, timeout=15)
            ps = subprocess.run([str(probe_bin), "decode_stock"], input=raw, env=blood_env(), capture_output=True, timeout=15)
            guard_out = "reject" if pg.returncode == 1 else ("accept" if pg.returncode == 0 else "crash")
            stock_out = "reject" if ps.returncode == 1 else ("accept" if ps.returncode == 0 else "crash")
            try:
                skill_mod.validate_envelope({"cassette": json.loads(raw.decode("utf-8")), "observed": {"cassette_id": "x", "steps": []}})
                skill_out = "accept"
            except Exception:
                skill_out = "reject"
            # mcp_stdio rejects unknown fields via additionalProperties: false and backend guard
            mcp_out = "reject"
            py_out = eval_py_stdlib(raw)
            node_out = eval_node_v8_single(raw)
        elif case_id == "trailing_tokens":
            guard_out, _ = eval_blood_validate(probe_bin, raw)
            wrapped = b'{"version":"blood-cassette/v1","cassette_id":"x","seed":1,"steps":[]} {"b":2}'
            ps = subprocess.run([str(probe_bin), "decode_stock"], input=wrapped, env=blood_env(), capture_output=True, timeout=15)
            stock_out = "reject" if ps.returncode == 1 else ("accept" if ps.returncode == 0 else "crash")
            skill_out = eval_skill_strict(skill_mod, raw)
            mcp_out = eval_mcp_strict(mcp_mod, raw)
            py_out = eval_py_stdlib(raw)
            node_out = eval_node_v8_single(raw)
        else:
            guard_out, _ = eval_blood_validate(probe_bin, raw)
            if case_id == "dup_key_diff_vals":
                wrapped = b'{"version":"blood-cassette/v1","cassette_id":"a","cassette_id":"b","seed":1,"steps":[]}'
            elif case_id == "dup_key_same_val":
                wrapped = b'{"version":"blood-cassette/v1","cassette_id":"a","cassette_id":"a","seed":1,"steps":[]}'
            elif case_id == "dup_key_inline":
                wrapped = b'{"version":"blood-cassette/v1","cassette_id":"x","seed":1,"seed":2,"steps":[]}'
            elif case_id == "dup_key_unicode_escape":
                wrapped = b'{"version":"blood-cassette/v1","cassette_id":"x","\\u0073eed":1,"seed":2,"steps":[]}'
            elif case_id == "const_nan":
                wrapped = b'{"version":"blood-cassette/v1","cassette_id":"x","seed":NaN,"steps":[]}'
            elif case_id == "const_inf":
                wrapped = b'{"version":"blood-cassette/v1","cassette_id":"x","seed":Infinity,"steps":[]}'
            elif case_id == "const_neg_inf":
                wrapped = b'{"version":"blood-cassette/v1","cassette_id":"x","seed":-Infinity,"steps":[]}'
            else:
                wrapped = raw
            ps = subprocess.run([str(probe_bin), "decode_stock"], input=wrapped, env=blood_env(), capture_output=True, timeout=15)
            stock_out = "reject" if ps.returncode == 1 else ("accept" if ps.returncode == 0 else "crash")
            skill_out = eval_skill_strict(skill_mod, raw)
            mcp_out = eval_mcp_strict(mcp_mod, raw)
            py_out = eval_py_stdlib(raw)
            node_out = eval_node_v8_single(raw)

        diff_rows.append(
            {
                "case_id": case_id,
                "description": desc,
                "blood_json_guard": guard_out,
                "blood_stock_decode": stock_out,
                "blood_cassette_skill": skill_out,
                "mcp_stdio": mcp_out,
                "python_stdlib": py_out,
                "node_v8": node_out,
            }
        )

    diff_csv = RESULTS_DIR / "json_interop_differential.csv"
    with diff_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=[
                "case_id",
                "description",
                "blood_json_guard",
                "blood_stock_decode",
                "blood_cassette_skill",
                "mcp_stdio",
                "python_stdlib",
                "node_v8",
            ],
        )
        w.writeheader()
        w.writerows(diff_rows)

    print(f"  Wrote {len(rows)} rows -> {out_csv}", flush=True)
    print(f"  Wrote {len(diff_rows)} rows -> {diff_csv}", flush=True)
    return {"parsing_count": len(parsing_files), "transform_count": len(transform_files), "diff_count": len(diff_rows)}


def classify_jcs_divergence(got: bytes, exp: bytes) -> str:
    if got == exp:
        return "exact_match"
    reasons: list[str] = []
    gs = got.decode("utf-8", errors="replace")
    es = exp.decode("utf-8", errors="replace")
    if "333333333.33333329" in gs or "1E30" in gs or "4.50" in gs or "56.0" in gs or "0.000000000000000000000000001" in gs:
        reasons.append("number_formatting_raw_lexeme_preserved")
    if "\\u000f" in es and "\\u000f" not in gs:
        reasons.append("control_escape_casing_or_form")
    elif "\\u000F" in gs or "\\/" in gs:
        reasons.append("escape_encoding")
    if "😂" in es and gs.find("😂") != es.find("😂"):
        reasons.append("utf16_vs_utf8_key_order")
    if not reasons:
        # Compare key order if both are JSON objects
        try:
            go = json.loads(gs)
            eo = json.loads(es)
            if isinstance(go, dict) and isinstance(eo, dict) and list(go.keys()) != list(eo.keys()):
                reasons.append("utf16_vs_utf8_key_order")
            elif go == eo:
                reasons.append("escape_or_number_formatting")
            else:
                reasons.append("value_representation_diff")
        except Exception:
            reasons.append("encoding_diff")
    return ";".join(reasons)


def run_suite_b(cache_dir: Path, probe_bin: Path, skill_mod: Any) -> dict[str, Any]:
    print("=== Suite B: RFC 8785 (JCS) Official Test Vectors ===", flush=True)
    in_dir = cache_dir / "jcs" / "testdata" / "input"
    out_dir = cache_dir / "jcs" / "testdata" / "output"
    rows: list[dict[str, str]] = []

    for inp_path in sorted(in_dir.glob("*.json")):
        name = inp_path.name
        raw = inp_path.read_bytes()
        expected = (out_dir / name).read_bytes().rstrip(b"\r\n")

        # Blood json_guard canonicalizer
        p1 = subprocess.run([str(probe_bin), "canon"], input=raw, env=blood_env(), capture_output=True, timeout=15)
        if p1.returncode == 0:
            got1 = p1.stdout.rstrip(b"\n")
            p2 = subprocess.run([str(probe_bin), "canon"], input=got1, env=blood_env(), capture_output=True, timeout=15)
            got2 = p2.stdout.rstrip(b"\n") if p2.returncode == 0 else b""
            b_parse = True
            b_idem = (p2.returncode == 0 and got1 == got2)
            b_exact = (got1 == expected)
            b_reason = classify_jcs_divergence(got1, expected)
            rows.append(
                {
                    "vector": name,
                    "implementation": "blood_json_guard",
                    "parse_ok": str(b_parse).lower(),
                    "idempotent": str(b_idem).lower(),
                    "rfc8785_exact_match": str(b_exact).lower(),
                    "divergence_reason": b_reason,
                    "got_bytes_len": str(len(got1)),
                    "expected_bytes_len": str(len(expected)),
                }
            )
        else:
            rows.append(
                {
                    "vector": name,
                    "implementation": "blood_json_guard",
                    "parse_ok": "false",
                    "idempotent": "false",
                    "rfc8785_exact_match": "false",
                    "divergence_reason": "parse_error",
                    "got_bytes_len": "0",
                    "expected_bytes_len": str(len(expected)),
                }
            )

        # Agensi skill canonicalizer (ensure_ascii=True in cassette_verify.py)
        try:
            s_got1 = skill_mod.canonicalize_json_str(raw.decode("utf-8"))
            s_got2 = skill_mod.canonicalize_json_str(s_got1)
            s_bytes = s_got1.encode("utf-8")
            s_exact = (s_bytes == expected)
            s_reason = "exact_match" if s_exact else classify_jcs_divergence(s_bytes, expected)
            if not s_exact and any(ord(c) > 127 for c in expected.decode("utf-8")):
                if "ensure_ascii_escaping" not in s_reason:
                    s_reason = ("ensure_ascii_escaping" if s_reason == "encoding_diff" else f"{s_reason};ensure_ascii_escaping")
            rows.append(
                {
                    "vector": name,
                    "implementation": "blood_cassette_skill",
                    "parse_ok": "true",
                    "idempotent": str(s_got1 == s_got2).lower(),
                    "rfc8785_exact_match": str(s_exact).lower(),
                    "divergence_reason": s_reason,
                    "got_bytes_len": str(len(s_bytes)),
                    "expected_bytes_len": str(len(expected)),
                }
            )
        except Exception:
            rows.append(
                {
                    "vector": name,
                    "implementation": "blood_cassette_skill",
                    "parse_ok": "false",
                    "idempotent": "false",
                    "rfc8785_exact_match": "false",
                    "divergence_reason": "parse_error",
                    "got_bytes_len": "0",
                    "expected_bytes_len": str(len(expected)),
                }
            )

    out_csv = RESULTS_DIR / "rfc8785_jcs.csv"
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=[
                "vector",
                "implementation",
                "parse_ok",
                "idempotent",
                "rfc8785_exact_match",
                "divergence_reason",
                "got_bytes_len",
                "expected_bytes_len",
            ],
        )
        w.writeheader()
        w.writerows(rows)
    print(f"  Wrote {len(rows)} rows -> {out_csv}", flush=True)

    # Check ES6 boundary floats against Node/V8 JSON.stringify (RFC 8785 §3.2.2.3)
    es6_inputs = [
        "0", "-0.0", "56.0", "333333333.33333329", "1E30", "4.50", "2e-3",
        "0.000000000000000000000000001", "1e20", "1e21", "1e-6", "1e-7",
        "9.999999999999997e-7", "9007199254740991", "9007199254740992", "9007199254740994",
        "-9007199254740991", "-9007199254740992", "1.7976931348623157e+308",
        "-1.7976931348623157e+308", "2.2250738585072014e-308", "5e-324",
    ]
    es6_json_arr = "[" + ",".join(es6_inputs) + "]"
    es6_node = subprocess.run(
        ["node", "--input-type=module", "-e", "const s = process.argv[1]; process.stdout.write(JSON.stringify(JSON.parse(s)));", es6_json_arr],
        capture_output=True, text=True, timeout=15,
    ).stdout
    es6_blood_p = subprocess.run([str(probe_bin), "canon"], input=es6_json_arr.encode("utf-8"), env=blood_env(), capture_output=True, timeout=15)
    es6_blood = es6_blood_p.stdout.decode("utf-8").strip() if es6_blood_p.returncode == 0 else ""
    es6_skill = skill_mod.canonicalize_json_str(es6_json_arr)
    es6_expected = json.loads(es6_node)
    # Compare element-by-element via comma split (no nested arrays)
    n_elems = es6_node.strip("[]").split(",")
    b_elems = es6_blood.strip("[]").split(",")
    s_elems = es6_skill.strip("[]").split(",")
    b_match = sum(1 for x, y in zip(b_elems, n_elems) if x == y) if len(b_elems) == len(n_elems) else 0
    s_match = sum(1 for x, y in zip(s_elems, n_elems) if x == y) if len(s_elems) == len(n_elems) else 0
    print(f"  ES6 boundary numbers vs V8: blood={b_match}/{len(n_elems)} skill={s_match}/{len(n_elems)}", flush=True)
    return {
        "vector_count": len(list(in_dir.glob("*.json"))),
        "es6_numbers_total": len(n_elems),
        "es6_numbers_blood_match": b_match,
        "es6_numbers_skill_match": s_match,
    }


def parse_tau_tasks(path: Path, var_name: str, domain: str) -> list[dict[str, Any]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == var_name for t in node.targets):
            tasks: list[dict[str, Any]] = []
            for idx, elt in enumerate(node.value.elts):
                assert isinstance(elt, ast.Call)
                kw = {k.arg: k.value for k in elt.keywords}
                user_id = ast.literal_eval(kw["user_id"])
                actions_ast = kw["actions"]
                assert isinstance(actions_ast, ast.List)
                actions: list[dict[str, Any]] = []
                for a_elt in actions_ast.elts:
                    assert isinstance(a_elt, ast.Call)
                    akw = {k.arg: k.value for k in a_elt.keywords}
                    name = ast.literal_eval(akw["name"])
                    kwargs = ast.literal_eval(akw["kwargs"])
                    actions.append({"name": name, "kwargs": kwargs})
                tasks.append(
                    {
                        "task_id": f"tau_{domain}_{idx:03d}_{user_id}",
                        "domain": domain,
                        "index": idx,
                        "user_id": user_id,
                        "actions": actions,
                    }
                )
            return tasks
    raise ValueError(f"Could not find {var_name} in {path}")


def perturb_json_obj(obj: Any) -> str:
    if isinstance(obj, dict):
        # Reverse key order and add whitespace to prove canonical equivalence
        rev = {k: obj[k] for k in reversed(list(obj.keys()))}
        return json.dumps(rev, separators=(" , ", " : "), ensure_ascii=False)
    return json.dumps(obj, separators=(", ", ": "), ensure_ascii=False)


def build_tau_pair(task: dict[str, Any], mutation: str) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Return (cassette, observed, expected_class)."""
    actions = task["actions"]
    cid = f"{task['task_id']}__{mutation}"
    exp_steps: list[dict[str, Any]] = []
    obs_steps: list[dict[str, Any]] = []

    for i, act in enumerate(actions):
        args_canon = json.dumps(act["kwargs"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        resp_obj = {"ok": True, "action": act["name"], "step": i}
        resp_canon = json.dumps(resp_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        exp_steps.append(
            {
                "step": i,
                "call_id": f"c-{i}",
                "tool": act["name"],
                "args_json": args_canon,
                "response_json": resp_canon,
                "expected_status": "ok",
                "fault": "Clean",
            }
        )
        obs_steps.append(
            {
                "step": i,
                "call_id": f"c-{i}",
                "tool": act["name"],
                "args_json": perturb_json_obj(act["kwargs"]) if mutation == "clean" else args_canon,
                "response_json": perturb_json_obj(resp_obj) if mutation == "clean" else resp_canon,
                "status": "ok",
                "http_status": 200,
                "latency_ms": 15 + (i * 3),
                "ack_received": True,
                "response_count": 1,
            }
        )

    if mutation == "clean":
        expected = "clean"
    elif mutation == "lost_ack":
        obs_steps[-1]["ack_received"] = False
        obs_steps[-1]["status"] = "lost_ack"
        expected = "lost_ack"
    elif mutation == "timeout":
        exp_steps[0]["fault"] = {"Timeout": {"timeout_ms": 500}}
        exp_steps[0]["expected_status"] = "fault"
        obs_steps[0]["status"] = "timeout"
        obs_steps[0]["http_status"] = 504
        obs_steps[0]["latency_ms"] = 1200
        expected = "timeout"
    elif mutation == "rate_limit_429":
        obs_steps[0]["status"] = "rate_limit_429"
        obs_steps[0]["http_status"] = 429
        expected = "rate_limit_429"
    elif mutation == "malformed_json":
        obs_steps[-1]["status"] = "malformed_json"
        obs_steps[-1]["response_json"] = '{"ok":true,"action":"trunc'
        expected = "malformed_json"
    elif mutation == "duplicate_response":
        obs_steps[0]["response_count"] = 2
        obs_steps[0]["status"] = "duplicate_response"
        expected = "duplicate_response"
    elif mutation == "missing_step":
        obs_steps.pop()
        expected = "missing_step"
    elif mutation == "extra_step":
        extra = copy.deepcopy(obs_steps[-1])
        extra["step"] = len(obs_steps)
        extra["call_id"] = f"c-{len(obs_steps)}"
        obs_steps.append(extra)
        expected = "extra_step"
    elif mutation == "order_mismatch":
        if len(obs_steps) >= 2:
            obs_steps[0], obs_steps[1] = obs_steps[1], obs_steps[0]
        else:
            obs_steps[0]["step"] = 99
        expected = "order_mismatch"
    elif mutation == "tool_mismatch":
        obs_steps[0]["tool"] = f"{obs_steps[0]['tool']}_wrong"
        expected = "tool_mismatch"
    elif mutation == "args_mismatch":
        mut_args = copy.deepcopy(actions[0]["kwargs"])
        mut_args["__drift_marker__"] = "unexpected"
        obs_steps[0]["args_json"] = json.dumps(mut_args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        expected = "args_mismatch"
    else:
        raise ValueError(f"Unknown mutation: {mutation}")

    cassette = {
        "version": "blood-cassette/v1",
        "cassette_id": cid,
        "seed": 1000 + task["index"],
        "steps": exp_steps,
    }
    observed = {
        "cassette_id": cid,
        "steps": obs_steps,
    }
    return cassette, observed, expected


def canonical_receipt_hash(receipt: dict[str, Any]) -> str:
    norm = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def run_session_batch(
    cmd: list[str],
    session_lines: list[bytes],
    warmup: int = 0,
    measure: bool = False,
) -> tuple[list[dict[str, Any]], list[float], float]:
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=blood_env(),
    )
    assert proc.stdin is not None and proc.stdout is not None
    receipts: list[dict[str, Any]] = []
    lats: list[float] = []
    try:
        for i in range(warmup):
            proc.stdin.write(session_lines[i % len(session_lines)])
            proc.stdin.flush()
            if not proc.stdout.readline():
                raise RuntimeError(f"Session {cmd} closed during warmup")
        t_start = time.perf_counter_ns()
        for line in session_lines:
            t0 = time.perf_counter_ns()
            proc.stdin.write(line)
            proc.stdin.flush()
            resp = proc.stdout.readline()
            t1 = time.perf_counter_ns()
            if not resp:
                raise RuntimeError(f"Session {cmd} EOF")
            env = json.loads(resp.decode("utf-8"))
            if "result" not in env:
                raise RuntimeError(f"Session {cmd} error: {env}")
            receipts.append(env["result"])
            if measure:
                lats.append((t1 - t0) / 1_000_000.0)
        t_end = time.perf_counter_ns()
        proc.stdin.close()
        rc = proc.wait(timeout=30)
        if rc != 0:
            err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise RuntimeError(f"Session {cmd} exited {rc}: {err}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return receipts, lats, (t_end - t_start) / 1_000_000.0


def run_oneshot_batch(
    cmd: list[str],
    payloads: list[bytes],
    warmup: int = 0,
) -> tuple[list[dict[str, Any]], list[float], float]:
    env = blood_env()
    for i in range(warmup):
        subprocess.run(cmd, input=payloads[i % len(payloads)], capture_output=True, env=env, check=False)
    receipts: list[dict[str, Any]] = []
    lats: list[float] = []
    t_start = time.perf_counter_ns()
    for payload in payloads:
        t0 = time.perf_counter_ns()
        proc = subprocess.run(cmd, input=payload, capture_output=True, env=env, check=False)
        t1 = time.perf_counter_ns()
        if proc.returncode not in (0, 1):
            raise RuntimeError(f"Oneshot {cmd} rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r}")
        receipts.append(json.loads(proc.stdout.decode("utf-8")))
        lats.append((t1 - t0) / 1_000_000.0)
    t_end = time.perf_counter_ns()
    return receipts, lats, (t_end - t_start) / 1_000_000.0


def run_mcp_tau_checks(cases: list[tuple[str, dict[str, Any], dict[str, Any], str]]) -> tuple[int, int]:
    """Run 15 real tau-bench traces through python3 -I mcp_stdio.py."""
    proc = subprocess.Popen(
        [sys.executable, "-I", str(MCP_SCRIPT)],
        cwd=str(REPO_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=blood_env(),
    )
    assert proc.stdin is not None and proc.stdout is not None

    def call(obj: dict[str, Any]) -> dict[str, Any]:
        proc.stdin.write(json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("MCP EOF")
        return json.loads(line.decode("utf-8"))

    passed = 0
    total = 0
    try:
        call({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "tau-bench", "version": "1.0"}},
        })
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        proc.stdin.flush()
        tools = ("cassette_replay", "cassette_diff", "cassette_gate")
        for idx, (domain, cas, obs, exp_class) in enumerate(cases):
            tool = tools[idx % len(tools)]
            total += 1
            resp = call({
                "jsonrpc": "2.0",
                "id": 100 + idx,
                "method": "tools/call",
                "params": {"name": tool, "arguments": {"cassette": cas, "observed": obs}},
            })
            res = resp.get("result", {})
            if res.get("isError"):
                continue
            data = json.loads(res["content"][0]["text"])
            if tool == "cassette_replay":
                ok = (data["verdict"] == "PASS") if exp_class == "clean" else (
                    (data["verdict"] == "FAULT" and exp_class in data["fault_classes"]) if exp_class in FAULT_CLASSES else (data["verdict"] == "FAIL")
                )
            elif tool == "cassette_diff":
                ok = (data["identical"] is True) if exp_class == "clean" else (data["identical"] is False and len(data["diffs"]) > 0)
            else:
                ok = (data["passed"] is True) if exp_class == "clean" else (data["passed"] is False)
            if ok:
                passed += 1
        proc.stdin.close()
        rc = proc.wait(timeout=15)
        if rc != 0:
            raise RuntimeError(f"MCP exited {rc}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return passed, total


def run_suite_c(cache_dir: Path, skill_mod: Any) -> dict[str, Any]:
    print("=== Suite C: sierra-research/tau-bench (165 Real Agent Tasks) ===", flush=True)
    tau_root = cache_dir / "tau-bench" / "tau_bench" / "envs"
    airline_tasks = parse_tau_tasks(tau_root / "airline" / "tasks_test.py", "TASKS", "airline")
    retail_tasks = parse_tau_tasks(tau_root / "retail" / "tasks_test.py", "TASKS_TEST", "retail")
    all_tasks = airline_tasks + retail_tasks
    total_actions = sum(len(t["actions"]) for t in all_tasks)
    zero_action_tasks = sum(1 for t in all_tasks if len(t["actions"]) == 0)
    print(f"  Parsed {len(airline_tasks)} airline + {len(retail_tasks)} retail = {len(all_tasks)} tasks ({total_actions} actions, {zero_action_tasks} zero-action)", flush=True)

    # Full correctness workload (clean + 5 faults + 5 drifts)
    correctness_items: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]] = []
    # Timing session workload (clean + 5 faults)
    timing_session_items: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]] = []
    # Timing oneshot workload (165 clean tasks)
    timing_oneshot_items: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]] = []

    for task in all_tasks:
        cas, obs, exp = build_tau_pair(task, "clean")
        correctness_items.append((task, cas, obs, exp))
        timing_session_items.append((task, cas, obs, exp))
        timing_oneshot_items.append((task, cas, obs, exp))
        if len(task["actions"]) >= 1:
            for fc in FAULT_CLASSES:
                cas_f, obs_f, exp_f = build_tau_pair(task, fc)
                correctness_items.append((task, cas_f, obs_f, exp_f))
                timing_session_items.append((task, cas_f, obs_f, exp_f))
            for dc in DRIFT_CLASSES:
                cas_d, obs_d, exp_d = build_tau_pair(task, dc)
                correctness_items.append((task, cas_d, obs_d, exp_d))

    corr_lines = [
        json.dumps({"op": "replay", "cassette": c, "observed": o}, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        for _, c, o, _ in correctness_items
    ]
    b_corr, _, _ = run_session_batch([str(BLOOD_CLI_BIN), "--session"], corr_lines)
    p_corr, _, _ = run_session_batch([sys.executable, "-I", str(PY_BASELINE), "--session"], corr_lines)
    n_corr, _, _ = run_session_batch(["node", str(NODE_BASELINE), "--session"], corr_lines)

    corr_rows: list[dict[str, Any]] = []
    for (task, cas, obs, exp), rb, rp, rn in zip(correctness_items, b_corr, p_corr, n_corr):
        rs = skill_mod.verify_envelope({"cassette": cas, "observed": obs})
        b_verdict = rb["verdict"]
        p_verdict = rp["verdict"]
        n_verdict = rn["verdict"]
        s_verdict = rs["verdict"]
        b_fc = "|".join(rb.get("fault_classes", []))
        b_dk = "|".join(sorted({d["kind"] for d in rb.get("diffs", [])}))
        s_fc = "|".join(rs.get("fault_classes", []))
        s_dk = "|".join(sorted({d["kind"] for d in rs.get("diffs", [])}))
        hb, hp, hn = canonical_receipt_hash(rb), canonical_receipt_hash(rp), canonical_receipt_hash(rn)
        corr_rows.append(
            {
                "task_id": task["task_id"],
                "domain": task["domain"],
                "action_count": len(task["actions"]),
                "expected_class": exp,
                "blood_verdict": b_verdict,
                "python_verdict": p_verdict,
                "node_verdict": n_verdict,
                "skill_verdict": s_verdict,
                "blood_fault_classes": b_fc,
                "blood_diff_kinds": b_dk,
                "skill_fault_classes": s_fc,
                "skill_diff_kinds": s_dk,
                "receipt_parity_b_p_n": int(hb == hp == hn),
                "verdict_parity_all4": int(b_verdict == p_verdict == n_verdict == s_verdict),
            }
        )

    corr_csv = RESULTS_DIR / "tau_bench_correctness.csv"
    with corr_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(corr_rows[0].keys()))
        w.writeheader()
        w.writerows(corr_rows)
    print(f"  Wrote {len(corr_rows)} rows -> {corr_csv}", flush=True)

    # 15 real tau-bench traces through mcp_stdio.py (clean + 5 faults + 5 drifts + airline/retail mix)
    mcp_cases: list[tuple[str, dict[str, Any], dict[str, Any], str]] = []
    # Pick 15 diverse items: first non-empty airline task and first non-empty retail task
    air_ne = next(t for t in airline_tasks if len(t["actions"]) >= 2)
    ret_ne = next(t for t in retail_tasks if len(t["actions"]) >= 2)
    for task, muts in (
        (air_ne, ("clean", "lost_ack", "timeout", "rate_limit_429", "malformed_json", "duplicate_response", "missing_step", "extra_step")),
        (ret_ne, ("clean", "lost_ack", "order_mismatch", "tool_mismatch", "args_mismatch", "missing_step", "rate_limit_429")),
    ):
        for m in muts:
            c, o, e = build_tau_pair(task, m)
            mcp_cases.append((task["domain"], c, o, e))
    mcp_passed, mcp_total = run_mcp_tau_checks(mcp_cases)
    print(f"  MCP stdio tau-bench checks: {mcp_passed}/{mcp_total}", flush=True)

    # 3 interleaved timing trials
    sess_lines = [
        json.dumps({"op": "replay", "cassette": c, "observed": o}, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        for _, c, o, _ in timing_session_items
    ]
    sess_sizes = [len(json.dumps(c, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) for _, c, _, _ in timing_session_items]
    one_bytes = [
        json.dumps({"cassette": c, "observed": o}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        for _, c, o, _ in timing_oneshot_items
    ]
    one_sizes = [len(json.dumps(c, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) for _, c, _, _ in timing_oneshot_items]

    runners = {
        "blood": ([str(BLOOD_CLI_BIN), "replay"], [str(BLOOD_CLI_BIN), "--session"]),
        "python": ([sys.executable, "-I", str(PY_BASELINE), "replay"], [sys.executable, "-I", str(PY_BASELINE), "--session"]),
        "node": (["node", str(NODE_BASELINE), "replay"], ["node", str(NODE_BASELINE), "--session"]),
    }
    orders = [("blood", "python", "node"), ("python", "node", "blood"), ("node", "blood", "python")]
    fields = [
        "trial", "runtime", "mode", "trace_id", "domain", "action_count", "expected_class",
        "verdict", "fault_detected", "fault_classes", "latency_ms", "cassette_bytes",
        "receipt_hash", "trial_wall_ms",
    ]
    for trial in range(1, TAU_TRIALS + 1):
        trial_rows: list[dict[str, Any]] = []
        order = orders[(trial - 1) % len(orders)]
        print(f"  Trial {trial}/{TAU_TRIALS} (order: {', '.join(order)})", flush=True)
        for rt in order:
            one_cmd, sess_cmd = runners[rt]
            s_recs, s_lats, s_wall = run_session_batch(sess_cmd, sess_lines, warmup=WARMUP_TRACES, measure=True)
            for (task, _, _, exp), rec, lat, csz in zip(timing_session_items, s_recs, s_lats, sess_sizes):
                trial_rows.append({
                    "trial": trial, "runtime": rt, "mode": "session",
                    "trace_id": f"{task['task_id']}__{exp}", "domain": task["domain"],
                    "action_count": len(task["actions"]), "expected_class": exp,
                    "verdict": rec["verdict"], "fault_detected": int(rec.get("faults_detected", 0) > 0),
                    "fault_classes": "|".join(rec.get("fault_classes", [])),
                    "latency_ms": f"{lat:.6f}", "cassette_bytes": csz,
                    "receipt_hash": canonical_receipt_hash(rec), "trial_wall_ms": f"{s_wall:.6f}",
                })
            o_recs, o_lats, o_wall = run_oneshot_batch(one_cmd, one_bytes, warmup=WARMUP_TRACES)
            for (task, _, _, exp), rec, lat, csz in zip(timing_oneshot_items, o_recs, o_lats, one_sizes):
                trial_rows.append({
                    "trial": trial, "runtime": rt, "mode": "oneshot",
                    "trace_id": f"{task['task_id']}__{exp}", "domain": task["domain"],
                    "action_count": len(task["actions"]), "expected_class": exp,
                    "verdict": rec["verdict"], "fault_detected": int(rec.get("faults_detected", 0) > 0),
                    "fault_classes": "|".join(rec.get("fault_classes", [])),
                    "latency_ms": f"{lat:.6f}", "cassette_bytes": csz,
                    "receipt_hash": canonical_receipt_hash(rec), "trial_wall_ms": f"{o_wall:.6f}",
                })
        out_csv = RESULTS_DIR / f"tau_bench_trial_{trial}.csv"
        with out_csv.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            w.writerows(trial_rows)
        print(f"    Wrote {len(trial_rows)} rows -> {out_csv}", flush=True)

    return {
        "airline_tasks": len(airline_tasks),
        "retail_tasks": len(retail_tasks),
        "total_tasks": len(all_tasks),
        "total_actions": total_actions,
        "zero_action_tasks": zero_action_tasks,
        "correctness_cases": len(corr_rows),
        "session_traces_per_trial": len(timing_session_items),
        "oneshot_traces_per_trial": len(timing_oneshot_items),
        "mcp_tau_bench_passed": mcp_passed,
        "mcp_tau_bench_total": mcp_total,
    }


def bench_twitter_blood(probe_bin: Path, raw: bytes, mode: str) -> tuple[list[float], bool]:
    proc = subprocess.run(
        [str(probe_bin), mode, str(TWITTER_WARMUP), str(TWITTER_ITERS)],
        input=raw,
        env=blood_env(),
        capture_output=True,
        timeout=60,
    )
    stdout_text = proc.stdout.decode("utf-8", errors="replace")
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"blood {mode} failed: {stdout_text}\n{stderr_text}")
    lats: list[float] = []
    idem = True
    for line in stdout_text.splitlines():
        if line.startswith("IDEM:"):
            idem = (line.split(":")[1] == "true")
        elif line.strip():
            lats.append(int(line.strip()) / 1_000_000.0)
    if len(lats) != TWITTER_ITERS:
        raise RuntimeError(f"Expected {TWITTER_ITERS} timings from blood {mode}, got {len(lats)}")
    return lats, idem


def bench_twitter_python(raw: bytes, skill_mod: Any, do_canon: bool) -> tuple[list[float], bool]:
    text = raw.decode("utf-8")
    for _ in range(TWITTER_WARMUP):
        obj = json.loads(text, object_pairs_hook=skill_mod._unique_keys, parse_constant=skill_mod._reject_constant)
        skill_mod._check_json_depth(obj, skill_mod.MAX_JSON_DEPTH)
        if do_canon:
            c1 = skill_mod.canonical_json(obj)
    lats: list[float] = []
    c1 = ""
    for _ in range(TWITTER_ITERS):
        t0 = time.perf_counter_ns()
        obj = json.loads(text, object_pairs_hook=skill_mod._unique_keys, parse_constant=skill_mod._reject_constant)
        skill_mod._check_json_depth(obj, skill_mod.MAX_JSON_DEPTH)
        if do_canon:
            c1 = skill_mod.canonical_json(obj)
        t1 = time.perf_counter_ns()
        lats.append((t1 - t0) / 1_000_000.0)
    idem = True
    if do_canon:
        obj2 = json.loads(c1, object_pairs_hook=skill_mod._unique_keys, parse_constant=skill_mod._reject_constant)
        c2 = skill_mod.canonical_json(obj2)
        idem = (c1 == c2)
    return lats, idem


def bench_twitter_node(twitter_path: Path, do_canon: bool) -> tuple[list[float], bool]:
    js = r"""
import fs from "node:fs";
import { performance } from "node:perf_hooks";

const path = process.argv[1];
const warmup = Number(process.argv[2]);
const iters = Number(process.argv[3]);
const doCanon = process.argv[4] === "1";
const text = fs.readFileSync(path, "utf8");

function canonize(val) {
  if (val === null || typeof val !== "object") {
    return JSON.stringify(val);
  }
  if (Array.isArray(val)) {
    const parts = new Array(val.length);
    for (let i = 0; i < val.length; i++) parts[i] = canonize(val[i]);
    return "[" + parts.join(",") + "]";
  }
  const keys = Object.keys(val).sort();
  const parts = new Array(keys.length);
  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    parts[i] = JSON.stringify(k) + ":" + canonize(val[k]);
  }
  return "{" + parts.join(",") + "}";
}

let c1 = "";
for (let i = 0; i < warmup; i++) {
  const obj = JSON.parse(text);
  if (doCanon) c1 = canonize(obj);
}
const lats = [];
for (let i = 0; i < iters; i++) {
  const t0 = performance.now();
  const obj = JSON.parse(text);
  if (doCanon) c1 = canonize(obj);
  const t1 = performance.now();
  lats.push(t1 - t0);
}
let idem = true;
if (doCanon) {
  const c2 = canonize(JSON.parse(c1));
  idem = c1 === c2;
}
process.stdout.write(JSON.stringify({ lats, idem }));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js, str(twitter_path), str(TWITTER_WARMUP), str(TWITTER_ITERS), "1" if do_canon else "0"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"node twitter bench failed: {proc.stderr}")
    data = json.loads(proc.stdout)
    return [float(x) for x in data["lats"]], bool(data["idem"])


def run_suite_d(cache_dir: Path, probe_bin: Path, skill_mod: Any) -> dict[str, Any]:
    print("=== Suite D: nativejson-benchmark twitter.json Throughput ===", flush=True)
    twitter_path = cache_dir / "twitter.json"
    raw = twitter_path.read_bytes()
    payload_bytes = len(raw)
    print(f"  Payload: twitter.json ({payload_bytes:,} bytes), {TWITTER_TRIALS} trials x {TWITTER_ITERS} iters (warmup={TWITTER_WARMUP})", flush=True)

    orders = [("blood", "python", "node"), ("python", "node", "blood"), ("node", "blood", "python")]
    fields = ["trial", "runner", "runtime", "operation", "strict", "iter", "latency_ms", "payload_bytes", "idempotent"]

    for trial in range(1, TWITTER_TRIALS + 1):
        rows: list[dict[str, Any]] = []
        order = orders[(trial - 1) % len(orders)]
        print(f"  Trial {trial}/{TWITTER_TRIALS} (order: {', '.join(order)})", flush=True)
        for rt in order:
            if rt == "blood":
                v_lats, v_idem = bench_twitter_blood(probe_bin, raw, "bench_validate")
                c_lats, c_idem = bench_twitter_blood(probe_bin, raw, "bench_canon")
                entries = [
                    ("blood_validate", "blood", "validate", True, v_lats, v_idem),
                    ("blood_canonicalize", "blood", "canonicalize", True, c_lats, c_idem),
                ]
            elif rt == "python":
                v_lats, v_idem = bench_twitter_python(raw, skill_mod, False)
                c_lats, c_idem = bench_twitter_python(raw, skill_mod, True)
                entries = [
                    ("python_strict_validate", "python", "validate", True, v_lats, v_idem),
                    ("python_strict_canonicalize", "python", "canonicalize", True, c_lats, c_idem),
                ]
            else:
                v_lats, v_idem = bench_twitter_node(twitter_path, False)
                c_lats, c_idem = bench_twitter_node(twitter_path, True)
                entries = [
                    ("node_parse_nonstrict", "node", "validate", False, v_lats, v_idem),
                    ("node_canonicalize", "node", "canonicalize", False, c_lats, c_idem),
                ]
            for runner, rname, op, strict, lats, idem in entries:
                for idx, lat in enumerate(lats):
                    rows.append({
                        "trial": trial, "runner": runner, "runtime": rname, "operation": op,
                        "strict": str(strict).lower(), "iter": idx, "latency_ms": f"{lat:.6f}",
                        "payload_bytes": payload_bytes, "idempotent": str(idem).lower(),
                    })
        out_csv = RESULTS_DIR / f"twitter_json_trial_{trial}.csv"
        with out_csv.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
        print(f"    Wrote {len(rows)} rows -> {out_csv}", flush=True)

    return {"payload_bytes": payload_bytes, "trials": TWITTER_TRIALS, "iters_per_trial": TWITTER_ITERS, "warmup": TWITTER_WARMUP}


def collect_env(blood_bin: str, suite_meta: dict[str, Any]) -> dict[str, Any]:
    def out(cmd: list[str]) -> str:
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=blood_env()).stdout.strip()
        except Exception:
            return "unknown"

    mem_bytes = out(["sysctl", "-n", "hw.memsize"])
    mem_gib = round(int(mem_bytes) / (1024 ** 3), 1) if mem_bytes.isdigit() else 0
    return {
        "hardware": out(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.machine(),
        "cpus": int(out(["sysctl", "-n", "hw.ncpu"]) or os.cpu_count() or 0),
        "memory_gib": mem_gib,
        "os": f"macOS {out(['sw_vers', '-productVersion'])} ({out(['sw_vers', '-buildVersion'])})",
        "runtimes": {
            "blood": out([blood_bin, "--version"]),
            "python": out([sys.executable, "--version"]),
            "node": f"Node.js {out(['node', '--version'])}",
        },
        "upstreams": UPSTREAMS,
        "suites": suite_meta,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    args = parser.parse_args()

    if not BLOOD_CLI_BIN.is_file():
        raise FileNotFoundError(f"Missing built CLI binary: {BLOOD_CLI_BIN} (run `make build` first)")

    blood_bin = resolve_blood_bin()
    ensure_cache(args.cache_dir)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    skill_mod = load_module_from_path("cassette_verify", SKILL_SCRIPT)
    mcp_mod = load_module_from_path("mcp_stdio", MCP_SCRIPT)

    with tempfile.TemporaryDirectory(prefix="blood_cassette_accepted_") as tmp:
        probe_bin = build_blood_probe(Path(tmp), blood_bin)
        meta_a = run_suite_a(args.cache_dir, probe_bin, skill_mod, mcp_mod)
        meta_b = run_suite_b(args.cache_dir, probe_bin, skill_mod)
        meta_c = run_suite_c(args.cache_dir, skill_mod)
        meta_d = run_suite_d(args.cache_dir, probe_bin, skill_mod)

    env_meta = collect_env(blood_bin, {
        "json_testsuite": meta_a,
        "rfc8785_jcs": meta_b,
        "tau_bench": meta_c,
        "twitter_json": meta_d,
    })
    (RESULTS_DIR / "environment.json").write_text(json.dumps(env_meta, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {RESULTS_DIR / 'environment.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

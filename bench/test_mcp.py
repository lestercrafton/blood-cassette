#!/usr/bin/env python3
"""Black-box acceptance tests for mcp_stdio.py launched via `python3 -I mcp_stdio.py`."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_SCRIPT = REPO_ROOT / "mcp_stdio.py"
MAX_LINE_BYTES = 1_048_576
SENTINEL_ENV_KEY = "BLOOD_CASSETTE_TEST_SECRET"
SENTINEL_ENV_VAL = "SENTINEL_SECRET_VALUE_98765"

FORBIDDEN_LEAK_SUBSTRINGS = (
    "/Users/",
    "/private/",
    "/tmp/",
    "/var/",
    "/blood-cassette",
    "scratch/blood-cassette",
    "mcp_stdio",
    ".py",
    "Traceback",
    'File "',
    "os.environ",
    SENTINEL_ENV_KEY,
    SENTINEL_ENV_VAL,
)
ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:/[^/\s\"']+){2,}")


def make_sample_pair() -> tuple[dict[str, Any], dict[str, Any]]:
    cassette = {
        "version": "blood-cassette/v1",
        "cassette_id": "mcp-blackbox-001",
        "seed": 42,
        "steps": [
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
        ],
    }
    observed = {
        "cassette_id": "mcp-blackbox-001",
        "steps": [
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
        ],
    }
    return cassette, observed


def assert_no_leaks(text: str, context: str) -> None:
    for forbidden in FORBIDDEN_LEAK_SUBSTRINGS:
        if forbidden in text:
            raise AssertionError(f"Leak ({forbidden!r}) in {context}: {text!r}")
    if ABS_PATH_RE.search(text):
        raise AssertionError(f"Filesystem-like path leaked in {context}: {text!r}")


def check_error_response_safety(resp: dict[str, Any], context: str) -> None:
    if "error" in resp:
        err = resp["error"]
        assert isinstance(err, dict), f"{context}: error must be object"
        msg = err.get("message", "")
        assert isinstance(msg, str) and msg.strip(), f"{context}: empty error.message"
        assert_no_leaks(msg, f"{context} JSON-RPC error.message")
        assert_no_leaks(json.dumps(err), f"{context} JSON-RPC error")
    result = resp.get("result")
    if isinstance(result, dict) and result.get("isError") is True:
        content = result.get("content", [])
        assert isinstance(content, list) and len(content) >= 1, f"{context}: missing error content"
        for item in content:
            assert isinstance(item, dict) and isinstance(item.get("text"), str)
            assert_no_leaks(item["text"], f"{context} isError content")


class McpClient:
    def __init__(self, extra_env: dict[str, str] | None = None) -> None:
        env = os.environ.copy()
        env["BLOOD_TOOLCHAIN_AUTO"] = "0"
        env["BLOOD_OFFLINE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env[SENTINEL_ENV_KEY] = SENTINEL_ENV_VAL
        if extra_env:
            env.update(extra_env)

        self.proc = subprocess.Popen(
            [sys.executable, "-I", str(MCP_SCRIPT)],
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )

    def send_raw(self, raw_bytes: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw_bytes)
        self.proc.stdin.flush()

    def send_json(self, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, separators=(",", ":"), ensure_ascii=True).encode("utf-8") + b"\n"
        self.send_raw(line)

    def recv_json(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        raw = self.proc.stdout.readline()
        if not raw:
            stderr = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc.stderr else ""
            raise AssertionError(f"Unexpected EOF from mcp_stdio.py (rc={self.proc.poll()}, stderr={stderr!r})")
        resp = json.loads(raw.decode("utf-8"))
        assert isinstance(resp, dict), f"Expected JSON object response, got {type(resp)}"
        check_error_response_safety(resp, "recv_json")
        return resp

    def request(self, obj: dict[str, Any]) -> dict[str, Any]:
        self.send_json(obj)
        return self.recv_json()

    def close(self) -> tuple[int, str]:
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            self.proc.stdin.close()
        stdout_rem = self.proc.stdout.read() if self.proc.stdout is not None else b""
        stderr_rem = self.proc.stderr.read() if self.proc.stderr is not None else b""
        rc = self.proc.wait(timeout=10)
        assert stdout_rem == b"", f"Unexpected trailing stdout bytes after tests: {stdout_rem!r}"
        return rc, stderr_rem.decode("utf-8", errors="replace")


def parse_tool_result(resp: dict[str, Any], expected_id: Any) -> tuple[bool, Any]:
    assert resp.get("jsonrpc") == "2.0"
    assert resp.get("id") == expected_id
    assert "result" in resp, f"Expected result in response, got {resp!r}"
    res = resp["result"]
    assert isinstance(res, dict)
    is_err = bool(res.get("isError"))
    content = res.get("content")
    assert isinstance(content, list) and len(content) == 1
    assert content[0].get("type") == "text"
    text = content[0].get("text")
    assert isinstance(text, str)
    if is_err:
        return True, text
    return False, json.loads(text)


def test_handshake_and_tools_list(client: McpClient) -> None:
    init_resp = client.request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test-mcp", "version": "0.1.0"},
            },
        }
    )
    assert init_resp["id"] == 1
    init_res = init_resp["result"]
    assert init_res["protocolVersion"] == "2025-11-25"
    assert init_res["serverInfo"]["name"] == "blood-cassette"
    version = json.loads((REPO_ROOT / "manifest.json").read_text())["version"]
    assert init_res["serverInfo"]["version"] == version
    assert json.loads((REPO_ROOT / "server.json").read_text())["version"] == version
    for member in ("core", "cli"):
        package = (REPO_ROOT / member / "package.blood").read_text()
        assert re.findall(r'^\s*version:\s*"([^"]+)"', package, re.MULTILINE) == [version], member
    assert "tools" in init_res["capabilities"]

    # Notification must not emit a response.
    client.send_json({"jsonrpc": "2.0", "method": "notifications/initialized"})

    ping_resp = client.request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

    list_resp = client.request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert list_resp["id"] == 3
    tools = list_resp["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    assert set(by_name.keys()) == {"cassette_replay", "cassette_diff", "cassette_gate"}

    for name, tool in by_name.items():
        schema = tool["inputSchema"]
        assert schema["type"] == "object", f"{name}: schema type must be object"
        assert schema["additionalProperties"] is False, f"{name}: additionalProperties must be False"
        assert set(schema["required"]) == {"cassette", "observed"}, f"{name}: bad required fields"
        assert set(schema["properties"].keys()) == {"cassette", "observed"}, f"{name}: bad properties"
        assert schema["properties"]["cassette"] == {"type": "object"}
        assert schema["properties"]["observed"] == {"type": "object"}


def test_valid_tools(client: McpClient) -> None:
    cassette, clean_obs = make_sample_pair()

    # 1. cassette_replay PASS
    is_err, data = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "cassette_replay",
                    "arguments": {"cassette": cassette, "observed": clean_obs},
                },
            }
        ),
        10,
    )
    assert not is_err
    assert data["verdict"] == "PASS"
    assert data["expected_steps"] == 2
    assert data["consumed_steps"] == 2
    assert data["faults_detected"] == 0
    assert data["diffs"] == []

    # 2. cassette_replay FAULT (lost_ack)
    faulted_obs = copy.deepcopy(clean_obs)
    faulted_obs["steps"][1]["ack_received"] = False
    faulted_obs["steps"][1]["status"] = "lost_ack"
    is_err, data = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "cassette_replay",
                    "arguments": {"cassette": cassette, "observed": faulted_obs},
                },
            }
        ),
        11,
    )
    assert not is_err
    assert data["verdict"] == "FAULT"
    assert data["faults_detected"] >= 1
    assert "lost_ack" in data["fault_classes"]

    # 3. cassette_diff identical
    is_err, data = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "cassette_diff",
                    "arguments": {"cassette": cassette, "observed": clean_obs},
                },
            }
        ),
        12,
    )
    assert not is_err
    assert data["identical"] is True
    assert data["diffs"] == []

    # 4. cassette_diff drifted
    drifted_obs = copy.deepcopy(clean_obs)
    drifted_obs["steps"][0]["args_json"] = '{"date":"2026-01-02","site":"demo-a"}'
    is_err, data = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "cassette_diff",
                    "arguments": {"cassette": cassette, "observed": drifted_obs},
                },
            }
        ),
        13,
    )
    assert not is_err
    assert data["identical"] is False
    assert any(d["kind"] == "args_mismatch" for d in data["diffs"])

    # 5. cassette_gate passed
    is_err, data = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {
                    "name": "cassette_gate",
                    "arguments": {"cassette": cassette, "observed": clean_obs},
                },
            }
        ),
        14,
    )
    assert not is_err
    assert data["passed"] is True
    assert data["verdict"] == "PASS"

    # 6. cassette_gate failed
    is_err, data = parse_tool_result(
        client.request(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {
                    "name": "cassette_gate",
                    "arguments": {"cassette": cassette, "observed": drifted_obs},
                },
            }
        ),
        15,
    )
    assert not is_err
    assert data["passed"] is False
    assert data["verdict"] == "FAIL"


def test_strict_json_rejections(client: McpClient) -> None:
    bad_raw_lines = [
        b'{"jsonrpc":"2.0","id":20,"id":21,"method":"ping"}\n',
        b'{"jsonrpc":"2.0","\\u0069d":22,"id":23,"method":"ping"}\n',
        b'{"jsonrpc":"2.0","id":24,"method":"ping","extra":{"\\u0061":1,"a":2}}\n',
        b'{"jsonrpc":"2.0","id":25,"method":"ping","nan":NaN}\n',
        b'{"jsonrpc":"2.0","id":26,"method":"ping","inf":Infinity}\n',
        b'{"jsonrpc":"2.0","id":27,"method":"ping","ninf":-Infinity}\n',
        b'{"jsonrpc":"2.0","id":28,"method":\n',
        b'\xff\xfe{"jsonrpc":"2.0","id":29,"method":"ping"}\n',
    ]
    for idx, line in enumerate(bad_raw_lines):
        client.send_raw(line)
        resp = client.recv_json()
        assert "error" in resp, f"Case {idx}: expected JSON-RPC error, got {resp!r}"
        assert resp["error"]["code"] == -32700, f"Case {idx}: expected -32700, got {resp!r}"

    # Stream remains healthy after strict JSON errors.
    ping_resp = client.request({"jsonrpc": "2.0", "id": 30, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 30, "result": {}}


def test_oversized_line_and_recovery(client: McpClient) -> None:
    prefix = b'{"jsonrpc":"2.0","id":40,"method":"ping","pad":"'
    suffix = b'"}\n'
    pad_len = (MAX_LINE_BYTES + 256) - len(prefix) - len(suffix)
    oversized = prefix + (b"x" * pad_len) + suffix
    assert len(oversized) > MAX_LINE_BYTES

    client.send_raw(oversized)
    resp = client.recv_json()
    assert "error" in resp, f"Expected JSON-RPC error on oversized line, got {resp!r}"
    assert resp["error"]["code"] == -32600

    # Subsequent valid line on same stdio stream must recover cleanly.
    ping_resp = client.request({"jsonrpc": "2.0", "id": 41, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 41, "result": {}}


def test_schema_violations_and_errors(client: McpClient) -> None:
    cassette, clean_obs = make_sample_pair()

    violation_calls = [
        # additionalProperties violation (path smuggling attempt)
        (
            50,
            {
                "name": "cassette_replay",
                "arguments": {
                    "cassette": cassette,
                    "observed": clean_obs,
                    "path": "/nonexistent/test/.ssh/id_rsa",
                },
            },
        ),
        # missing required key 'observed'
        (
            51,
            {
                "name": "cassette_diff",
                "arguments": {"cassette": cassette},
            },
        ),
        # unknown tool
        (
            52,
            {
                "name": "read_local_file",
                "arguments": {"cassette": cassette, "observed": clean_obs},
            },
        ),
        # non-object argument
        (
            53,
            {
                "name": "cassette_gate",
                "arguments": {"cassette": cassette, "observed": "not-an-object"},
            },
        ),
        # backend validation rejection (unsupported schema version)
        (
            54,
            {
                "name": "cassette_replay",
                "arguments": {
                    "cassette": {**cassette, "version": "wrong-schema/v999"},
                    "observed": clean_obs,
                },
            },
        ),
    ]

    for req_id, params in violation_calls:
        resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": params,
            }
        )
        is_err, err_text = parse_tool_result(resp, req_id)
        assert is_err is True, f"req_id={req_id}: expected isError=True, got {resp!r}"
        assert_no_leaks(err_text, f"schema violation req_id={req_id}")

    # Unknown JSON-RPC method check
    unknown_method = client.request({"jsonrpc": "2.0", "id": 55, "method": "nonexistent/method"})
    assert unknown_method["error"]["code"] == -32601


def test_backend_unavailable_no_path_leak() -> None:
    client = McpClient(extra_env={"BLOOD_CASSETTE_BIN": "/nonexistent/missing/blood-cassette"})
    try:
        cassette, clean_obs = make_sample_pair()
        resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "cassette_replay",
                    "arguments": {"cassette": cassette, "observed": clean_obs},
                },
            }
        )
        is_err, err_text = parse_tool_result(resp, 1)
        assert is_err is True
        assert_no_leaks(err_text, "backend unavailable")
    finally:
        rc, stderr = client.close()
        assert rc == 0, f"mcp_stdio exited with {rc}, stderr={stderr!r}"
        assert_no_leaks(stderr, "backend unavailable stderr")


def test_rate_limit_exhaustion() -> None:
    client = McpClient()
    try:
        cassette, clean_obs = make_sample_pair()
        start = time.monotonic()
        # 60 calls within 10s window are permitted
        for i in range(60):
            resp = client.request(
                {
                    "jsonrpc": "2.0",
                    "id": 1000 + i,
                    "method": "tools/call",
                    "params": {
                        "name": "cassette_gate",
                        "arguments": {"cassette": cassette, "observed": clean_obs},
                    },
                }
            )
            is_err, data = parse_tool_result(resp, 1000 + i)
            assert not is_err, f"Call {i + 1}/60 unexpectedly failed: {data!r}"
            assert data["passed"] is True

        elapsed = time.monotonic() - start
        assert elapsed < 9.5, f"60 calls took {elapsed:.2f}s (exceeded 10s sliding window)"

        # 61st call within 10s must be denied with isError: true
        denied_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 1060,
                "method": "tools/call",
                "params": {
                    "name": "cassette_gate",
                    "arguments": {"cassette": cassette, "observed": clean_obs},
                },
            }
        )
        is_err, err_text = parse_tool_result(denied_resp, 1060)
        assert is_err is True, f"61st call should be rate-limited, got {denied_resp!r}"
        assert "rate limit" in err_text.lower()
        assert_no_leaks(err_text, "rate limit denial")
    finally:
        rc, stderr = client.close()
        assert rc == 0, f"mcp_stdio exited with {rc}, stderr={stderr!r}"
        assert_no_leaks(stderr, "rate limit stderr")


def test_no_pycache_created() -> None:
    pycache_dirs = list(REPO_ROOT.rglob("__pycache__"))
    pyc_files = list(REPO_ROOT.rglob("*.pyc"))
    assert not pycache_dirs, f"Unexpected __pycache__ directories found: {pycache_dirs}"
    assert not pyc_files, f"Unexpected .pyc files found: {pyc_files}"


def main() -> int:
    tests_passed = 0
    client = McpClient()
    try:
        test_handshake_and_tools_list(client)
        print("[PASS] handshake + tools/list schema invariants")
        tests_passed += 1

        test_valid_tools(client)
        print("[PASS] cassette_replay (PASS/FAULT), cassette_diff (identical/drifted), cassette_gate (passed/failed)")
        tests_passed += 1

        test_strict_json_rejections(client)
        print("[PASS] strict JSON rejections (duplicate keys, \\u0061 vs a, NaN/Infinity/-Infinity, truncated, non-UTF-8)")
        tests_passed += 1

        test_oversized_line_and_recovery(client)
        print("[PASS] >1 MiB line rejection + subsequent valid line recovery on same stdio stream")
        tests_passed += 1

        test_schema_violations_and_errors(client)
        print("[PASS] schema violations (additionalProperties, missing required, unknown tool) -> isError: true")
        tests_passed += 1
    finally:
        rc, stderr = client.close()
        assert rc == 0, f"mcp_stdio exited with {rc}, stderr={stderr!r}"
        assert_no_leaks(stderr, "main client stderr")

    test_backend_unavailable_no_path_leak()
    print("[PASS] backend error leak check (zero paths, tracebacks, or env vars)")
    tests_passed += 1

    test_rate_limit_exhaustion()
    print("[PASS] sliding-window rate limit (>60 calls / 10s) -> isError: true denial")
    tests_passed += 1

    test_no_pycache_created()
    print("[PASS] zero __pycache__ or *.pyc artifacts in workspace")
    tests_passed += 1

    print(f"\nALL {tests_passed} MCP BLACK-BOX ACCEPTANCE SUITES PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

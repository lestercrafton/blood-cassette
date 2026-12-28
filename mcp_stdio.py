#!/usr/bin/env python3
"""Stdio MCP bridge for blood-cassette (Python 3.10+ stdlib only, run with python3 -I)."""

from __future__ import annotations

import collections
import json
import os
import re
import selectors
import subprocess
import sys
import time
from typing import Any

SERVER_NAME = "blood-cassette"
SERVER_VERSION = "0.2.0"
MAX_LINE_BYTES = 1_048_576
MAX_JSON_DEPTH = 128
MAX_BACKEND_LINE_BYTES = 2_097_152
RATE_LIMIT_MAX_CALLS = 60
RATE_LIMIT_WINDOW_SEC = 10.0
SUBPROCESS_TIMEOUT_SEC = 10.0

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

_PATH_LIKE_RE = re.compile(r"(?:[A-Za-z]:)?(?:[/\\][^/\s\"']+){2,}")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "cassette_replay",
        "description": (
            "Replay an observed AI agent trace against a canonical blood-cassette/v1 cassette, "
            "enforcing linear step accounting and 5-class fault detection."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["cassette", "observed"],
            "properties": {
                "cassette": {"type": "object"},
                "observed": {"type": "object"},
            },
        },
    },
    {
        "name": "cassette_diff",
        "description": (
            "Diff expected cassette tool calls against an observed agent trace for missing/extra "
            "steps, ordering, tool, argument, and response drift."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["cassette", "observed"],
            "properties": {
                "cassette": {"type": "object"},
                "observed": {"type": "object"},
            },
        },
    },
    {
        "name": "cassette_gate",
        "description": (
            "Run a deterministic CI regression gate check on an observed agent trace against a cassette."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["cassette", "observed"],
            "properties": {
                "cassette": {"type": "object"},
                "observed": {"type": "object"},
            },
        },
    },
]

TOOL_TO_OP = {
    "cassette_replay": "replay",
    "cassette_diff": "diff",
    "cassette_gate": "gate",
}


class SessionBackendError(Exception):
    """Sanitized backend failure safe to surface in MCP tool error text."""


def _reject_constant(token: str) -> None:
    raise ValueError(f"Non-RFC-8259 numeric constant rejected: {token}")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError("Duplicate JSON object key rejected.")
        out[key] = val
    return out


def _check_json_depth(root: Any, max_depth: int = MAX_JSON_DEPTH) -> None:
    stack: list[tuple[Any, int]] = [(root, 0)]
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


def parse_strict_json_bytes(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid UTF-8 in JSON input.") from exc
    if not text.strip():
        raise ValueError("Empty JSON input.")
    parsed = json.loads(
        text,
        object_pairs_hook=_unique_keys,
        parse_constant=_reject_constant,
    )
    _check_json_depth(parsed, MAX_JSON_DEPTH)
    return parsed


def sanitize_error_text(msg: object) -> str:
    if not isinstance(msg, str) or not msg.strip():
        return "Request rejected."
    clean = msg.replace("\r", " ").replace("\n", " ").strip()
    clean = _PATH_LIKE_RE.sub("[redacted]", clean)
    for forbidden in ("Traceback", 'File "', "os.environ"):
        if forbidden in clean:
            return "Request failed due to internal validation error."
    if len(clean) > 240:
        clean = clean[:237] + "..."
    return clean


def read_bounded_line(stream: Any) -> tuple[bytes | None, bool]:
    """Read one newline-delimited line up to MAX_LINE_BYTES without unbounded buffering."""
    chunk = stream.readline(MAX_LINE_BYTES + 1)
    if not chunk:
        return None, False
    if not chunk.endswith(b"\n"):
        if len(chunk) > MAX_LINE_BYTES:
            while True:
                more = stream.readline(65536)
                if not more or more.endswith(b"\n"):
                    break
            return b"", True
        line = chunk[:-1] if chunk.endswith(b"\r") else chunk
        return line, False
    line = chunk[:-1]
    if line.endswith(b"\r"):
        line = line[:-1]
    if len(line) > MAX_LINE_BYTES:
        return b"", True
    return line, False


class SlidingWindowRateLimiter:
    def __init__(self, max_calls: int, window_sec: float) -> None:
        self._max_calls = max_calls
        self._window_sec = window_sec
        self._timestamps: collections.deque[float] = collections.deque()

    def allow(self) -> bool:
        now = time.monotonic()
        cutoff = now - self._window_sec
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) >= self._max_calls:
            return False
        self._timestamps.append(now)
        return True


class BloodSessionClient:
    def __init__(self, bin_path: str | None = None) -> None:
        if bin_path:
            self._bin_path = bin_path
        else:
            env_bin = os.environ.get("BLOOD_CASSETTE_BIN", "").strip()
            if env_bin:
                self._bin_path = env_bin
            else:
                base_dir = os.path.dirname(os.path.abspath(__file__))
                self._bin_path = os.path.join(base_dir, "cli", "blood-cassette")
        self._proc: subprocess.Popen[bytes] | None = None
        self._rx_buf = bytearray()

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        self._rx_buf.clear()
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _ensure_proc(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self.close()
        if not os.path.isfile(self._bin_path) or not os.access(self._bin_path, os.X_OK):
            raise SessionBackendError("Evaluation backend unavailable.")
        try:
            self._proc = subprocess.Popen(
                [self._bin_path, "--session"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={"BLOOD_TOOLCHAIN_AUTO": "0", "BLOOD_OFFLINE": "1"},
                bufsize=0,
            )
        except OSError as exc:
            raise SessionBackendError("Failed to start evaluation backend.") from exc
        return self._proc

    def _read_line(self, proc: subprocess.Popen[bytes], timeout_sec: float) -> bytes:
        if proc.stdout is None:
            raise SessionBackendError("Backend output stream unavailable.")
        fd = proc.stdout.fileno()
        deadline = time.monotonic() + timeout_sec
        sel = selectors.DefaultSelector()
        sel.register(fd, selectors.EVENT_READ)
        try:
            while True:
                nl_idx = self._rx_buf.find(b"\n")
                if nl_idx != -1:
                    line = bytes(self._rx_buf[:nl_idx])
                    del self._rx_buf[: nl_idx + 1]
                    return line
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    raise SessionBackendError("Evaluation backend timed out.")
                events = sel.select(timeout=remaining)
                if not events:
                    raise SessionBackendError("Evaluation backend timed out.")
                try:
                    chunk = os.read(fd, 65536)
                except OSError as exc:
                    raise SessionBackendError("Evaluation backend read failed.") from exc
                if not chunk:
                    raise SessionBackendError("Evaluation backend exited unexpectedly.")
                self._rx_buf.extend(chunk)
                if len(self._rx_buf) > MAX_BACKEND_LINE_BYTES:
                    raise SessionBackendError("Evaluation backend output exceeded size limit.")
        finally:
            sel.close()

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            encoded = json.dumps(
                payload,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise SessionBackendError("Invalid JSON request payload.") from exc

        if len(encoded) > MAX_LINE_BYTES:
            raise SessionBackendError("Serialized request exceeds 1 MiB limit.")

        proc = self._ensure_proc()
        if proc.stdin is None:
            self.close()
            raise SessionBackendError("Backend input stream unavailable.")

        try:
            proc.stdin.write(encoded + b"\n")
            proc.stdin.flush()
            resp_line = self._read_line(proc, SUBPROCESS_TIMEOUT_SEC)
        except SessionBackendError:
            self.close()
            raise
        except OSError as exc:
            self.close()
            raise SessionBackendError("Evaluation backend communication failed.") from exc

        try:
            resp = parse_strict_json_bytes(resp_line)
        except ValueError as exc:
            self.close()
            raise SessionBackendError("Evaluation backend returned invalid JSON.") from exc

        if type(resp) is not dict:
            self.close()
            raise SessionBackendError("Evaluation backend returned invalid envelope.")
        return resp


def _write_json_rpc(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    sys.stdout.buffer.write(line.encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": sanitize_error_text(message)},
    }


def _tool_error(message: str) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": sanitize_error_text(message)}],
        "isError": True,
    }


def _tool_success(result_obj: Any) -> dict[str, Any]:
    text = json.dumps(result_obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": False,
    }


def _handle_tools_call(
    params: Any,
    limiter: SlidingWindowRateLimiter,
    client: BloodSessionClient,
) -> dict[str, Any]:
    if not limiter.allow():
        return _tool_error("Rate limit exceeded; retry later.")

    if type(params) is not dict:
        return _tool_error("Invalid tool call parameters.")

    tool_name = params.get("name")
    if type(tool_name) is not str or tool_name not in TOOL_TO_OP:
        return _tool_error("Unknown tool requested.")

    arguments = params.get("arguments")
    if type(arguments) is not dict:
        return _tool_error("Tool arguments must be a JSON object.")

    arg_keys = set(arguments.keys())
    expected_keys = {"cassette", "observed"}
    if arg_keys != expected_keys:
        return _tool_error("Tool arguments must contain only 'cassette' and 'observed'.")

    cassette = arguments.get("cassette")
    observed = arguments.get("observed")
    if type(cassette) is not dict or type(observed) is not dict:
        return _tool_error("Both 'cassette' and 'observed' must be JSON objects.")

    op = TOOL_TO_OP[tool_name]
    try:
        resp = client.request({"op": op, "cassette": cassette, "observed": observed})
    except SessionBackendError as exc:
        return _tool_error(str(exc))

    exit_code = resp.get("exit_code")
    if exit_code in (0, 1) and "result" in resp:
        return _tool_success(resp["result"])

    err_msg = resp.get("error", "Validation failed.")
    return _tool_error(sanitize_error_text(err_msg))


def _is_valid_rpc_id(val: Any) -> bool:
    return val is None or type(val) in (str, int)


def handle_request(
    req: Any,
    limiter: SlidingWindowRateLimiter,
    client: BloodSessionClient,
) -> dict[str, Any] | None:
    if type(req) is not dict:
        return _rpc_error(None, -32600, "Invalid Request: expected JSON object.")

    has_id = "id" in req
    req_id = req.get("id")
    if has_id and not _is_valid_rpc_id(req_id):
        return _rpc_error(None, -32600, "Invalid Request: invalid id.")

    if req.get("jsonrpc") != "2.0":
        return _rpc_error(req_id if has_id else None, -32600, "Invalid Request: jsonrpc must be '2.0'.")

    method = req.get("method")
    if type(method) is not str:
        return _rpc_error(req_id if has_id else None, -32600, "Invalid Request: method must be string.")

    if method == "notifications/initialized":
        if has_id and req_id is not None:
            return _rpc_result(req_id, {})
        return None

    if not has_id:
        # Other JSON-RPC notifications receive no response.
        return None

    if method == "initialize":
        params = req.get("params")
        client_proto = None
        if type(params) is dict:
            pv = params.get("protocolVersion")
            if type(pv) is str and pv in SUPPORTED_PROTOCOL_VERSIONS:
                client_proto = pv
        proto = client_proto or DEFAULT_PROTOCOL_VERSION
        return _rpc_result(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )

    if method == "ping":
        return _rpc_result(req_id, {})

    if method == "tools/list":
        return _rpc_result(req_id, {"tools": TOOLS})

    if method == "tools/call":
        result = _handle_tools_call(req.get("params"), limiter, client)
        return _rpc_result(req_id, result)

    return _rpc_error(req_id, -32601, "Method not found.")


def main() -> int:
    limiter = SlidingWindowRateLimiter(RATE_LIMIT_MAX_CALLS, RATE_LIMIT_WINDOW_SEC)
    client = BloodSessionClient()
    try:
        while True:
            raw_line, oversized = read_bounded_line(sys.stdin.buffer)
            if raw_line is None:
                break
            if oversized:
                _write_json_rpc(
                    _rpc_error(None, -32600, "Invalid Request: line exceeds 1 MiB limit.")
                )
                continue
            if not raw_line.strip():
                continue

            try:
                req = parse_strict_json_bytes(raw_line)
            except (ValueError, RecursionError):
                _write_json_rpc(_rpc_error(None, -32700, "Parse error: invalid JSON."))
                continue

            try:
                resp = handle_request(req, limiter, client)
            except Exception:
                req_id = req.get("id") if type(req) is dict and _is_valid_rpc_id(req.get("id")) else None
                resp = _rpc_error(req_id, -32603, "Internal error.")

            if resp is not None:
                _write_json_rpc(resp)
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

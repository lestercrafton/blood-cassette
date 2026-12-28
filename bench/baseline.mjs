#!/usr/bin/env node
// Node.js v25 JSON cassette replay + 5-class fault detector baseline (zero external deps).

import * as fs from "node:fs";
import * as readline from "node:readline";

const SCHEMA_VERSION = "blood-cassette/v1";
const MAX_INPUT_BYTES = 1048576;
const DEFAULT_TIMEOUT_MS = 30000;
const U64_MAX_BIGINT = 18446744073709551615n;

const TOOL_STEP_FIELDS = new Set([
  "step",
  "call_id",
  "tool",
  "args_json",
  "response_json",
  "expected_status",
  "fault",
]);
const OBSERVED_STEP_FIELDS = new Set([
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
]);
const CASSETTE_FIELDS = new Set(["version", "cassette_id", "seed", "steps"]);
const OBSERVED_TRACE_FIELDS = new Set(["cassette_id", "steps"]);
const TRACE_PAIR_FIELDS = new Set(["cassette", "observed"]);
const SESSION_REQ_FIELDS = new Set([
  "op",
  "cassette_id",
  "seed",
  "steps",
  "cassette",
  "observed",
  "rounds",
]);

class ValidationError extends Error {}

function requireU64(val, fieldName, rawText) {
  if (typeof val !== "number" || !Number.isInteger(val) || val < 0) {
    throw new ValidationError(`field ${fieldName} must be u64`);
  }
  if (val > Number.MAX_SAFE_INTEGER) {
    if (val >= 18446744073709551616 && !rawText) {
      throw new ValidationError(`field ${fieldName} exceeds u64::MAX`);
    }
    if (rawText) {
      JSON.parse(rawText, (_k, v, ctx) => {
        if (typeof v === "number" && v > Number.MAX_SAFE_INTEGER && ctx && typeof ctx.source === "string") {
          if (/[.eE]/.test(ctx.source)) {
            if (!Number.isFinite(v) || v > 18446744073709550000) {
              throw new ValidationError(`field ${fieldName} exceeds u64::MAX`);
            }
          } else {
            const bi = BigInt(ctx.source);
            if (bi < 0n || bi > U64_MAX_BIGINT) {
              throw new ValidationError(`field ${fieldName} exceeds u64::MAX`);
            }
          }
        }
        return v;
      });
    }
  }
  return val;
}

function requireStr(val, fieldName) {
  if (typeof val !== "string") {
    throw new ValidationError(`field ${fieldName} must be string`);
  }
  return val;
}

function requireBool(val, fieldName) {
  if (typeof val !== "boolean") {
    throw new ValidationError(`field ${fieldName} must be bool`);
  }
  return val;
}

// Strict duplicate-key + 128-level depth check over RFC 8259 JSON text (JSON.parse rejects NaN/Infinity/trailing).
const MAX_JSON_DEPTH = 128;
function checkNoDuplicateKeys(text) {
  const n = text.length;
  let i = 0;

  function skipWs() {
    while (i < n) {
      const c = text.charCodeAt(i);
      if (c === 32 || c === 9 || c === 10 || c === 13) i++;
      else break;
    }
  }

  function parseString() {
    // text[i] === '"'
    const start = i;
    i++;
    let hasEscape = false;
    while (i < n) {
      const c = text.charCodeAt(i);
      if (c === 34) {
        i++;
        if (!hasEscape) return text.slice(start + 1, i - 1);
        return JSON.parse(text.slice(start, i));
      }
      if (c === 92) {
        hasEscape = true;
        i += 2;
      } else {
        i++;
      }
    }
    throw new ValidationError("unterminated JSON string");
  }

  function scanValue(depth) {
    skipWs();
    if (i >= n) throw new ValidationError("unexpected end of JSON");
    const c = text.charCodeAt(i);
    if (c === 123) {
      // '{'
      if (depth + 1 > MAX_JSON_DEPTH) throw new ValidationError("JSON nesting depth limit (128) exceeded");
      i++;
      skipWs();
      const seen = new Set();
      if (i < n && text.charCodeAt(i) === 125) {
        i++;
        return;
      }
      while (i < n) {
        skipWs();
        if (text.charCodeAt(i) !== 34) throw new ValidationError("expected object key");
        const key = parseString();
        if (seen.has(key)) throw new ValidationError(`duplicate JSON key: ${key}`);
        seen.add(key);
        skipWs();
        if (text.charCodeAt(i) !== 58) throw new ValidationError("expected ':'");
        i++;
        scanValue(depth + 1);
        skipWs();
        if (text.charCodeAt(i) === 44) {
          i++;
        } else if (text.charCodeAt(i) === 125) {
          i++;
          return;
        } else {
          throw new ValidationError("expected ',' or '}'");
        }
      }
      throw new ValidationError("unterminated JSON object");
    } else if (c === 91) {
      // '['
      if (depth + 1 > MAX_JSON_DEPTH) throw new ValidationError("JSON nesting depth limit (128) exceeded");
      i++;
      skipWs();
      if (i < n && text.charCodeAt(i) === 93) {
        i++;
        return;
      }
      while (i < n) {
        scanValue(depth + 1);
        skipWs();
        if (text.charCodeAt(i) === 44) {
          i++;
        } else if (text.charCodeAt(i) === 93) {
          i++;
          return;
        } else {
          throw new ValidationError("expected ',' or ']'");
        }
      }
      throw new ValidationError("unterminated JSON array");
    } else if (c === 34) {
      parseString();
    } else {
      while (i < n) {
        const ch = text.charCodeAt(i);
        if (
          ch === 44 ||
          ch === 93 ||
          ch === 125 ||
          ch === 32 ||
          ch === 9 ||
          ch === 10 ||
          ch === 13
        ) {
          break;
        }
        i++;
      }
    }
  }

  scanValue(0);
  skipWs();
  if (i !== n) throw new ValidationError("trailing tokens after JSON document");
}

function parseJsonStrict(text) {
  if (!text || !text.trim()) throw new ValidationError("empty JSON input");
  let val;
  try {
    val = JSON.parse(text);
  } catch (err) {
    throw new ValidationError(`invalid JSON: ${err.message}`);
  }
  checkNoDuplicateKeys(text);
  return val;
}

function canonicalStringify(val) {
  if (val === null || typeof val !== "object") {
    return JSON.stringify(val);
  }
  if (Array.isArray(val)) {
    return "[" + val.map(canonicalStringify).join(",") + "]";
  }
  const keys = Object.keys(val).sort();
  return "{" + keys.map((k) => JSON.stringify(k) + ":" + canonicalStringify(val[k])).join(",") + "}";
}

function canonicalizeJsonStr(text) {
  return canonicalStringify(parseJsonStrict(text));
}

function isPlainObject(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

function checkFaultKind(val, rawText) {
  if (typeof val === "string") {
    if (val !== "Clean" && val !== "LostAck") {
      throw new ValidationError(`unknown unit FaultKind: ${val}`);
    }
    return;
  }
  if (isPlainObject(val)) {
    const keys = Object.keys(val);
    if (keys.length !== 1) throw new ValidationError("FaultKind object must have 1 variant key");
    const tag = keys[0];
    const expected = {
      Timeout: "timeout_ms",
      RateLimit429: "retry_after_ms",
      MalformedJson: "truncate_at",
      DuplicateResponse: "count",
    };
    const reqKey = expected[tag];
    if (!reqKey) throw new ValidationError(`unknown FaultKind variant: ${tag}`);
    const inner = val[tag];
    if (!isPlainObject(inner)) throw new ValidationError("expected object for FaultKind payload");
    const ikeys = Object.keys(inner);
    if (ikeys.length !== 1 || ikeys[0] !== reqKey) {
      throw new ValidationError(`FaultKind payload must contain field ${reqKey}`);
    }
    requireU64(inner[reqKey], `fault.${tag}.${reqKey}`, rawText);
    return;
  }
  throw new ValidationError("FaultKind must be a string or single-key object");
}

function validateToolStep(st, rawText) {
  if (!isPlainObject(st)) throw new ValidationError("ToolStep must be a JSON object");
  for (const k of Object.keys(st)) {
    if (!TOOL_STEP_FIELDS.has(k)) throw new ValidationError(`unknown ToolStep field: ${k}`);
  }
  for (const req of TOOL_STEP_FIELDS) {
    if (!(req in st)) throw new ValidationError(`missing ToolStep field: ${req}`);
  }
  requireU64(st.step, "step", rawText);
  requireStr(st.call_id, "call_id");
  requireStr(st.tool, "tool");
  requireStr(st.args_json, "args_json");
  requireStr(st.response_json, "response_json");
  requireStr(st.expected_status, "expected_status");
  checkFaultKind(st.fault, rawText);
}

function validateCassette(cas, rawText) {
  if (!isPlainObject(cas)) throw new ValidationError("Cassette must be a JSON object");
  for (const k of Object.keys(cas)) {
    if (!CASSETTE_FIELDS.has(k)) throw new ValidationError(`unknown Cassette field: ${k}`);
  }
  for (const req of CASSETTE_FIELDS) {
    if (!(req in cas)) throw new ValidationError(`missing Cassette field: ${req}`);
  }
  requireStr(cas.version, "version");
  if (cas.version !== SCHEMA_VERSION) {
    throw new ValidationError(`unsupported cassette version: ${cas.version}`);
  }
  requireStr(cas.cassette_id, "cassette_id");
  requireU64(cas.seed, "seed", rawText);
  if (!Array.isArray(cas.steps)) throw new ValidationError("steps must be a JSON array");
  for (const st of cas.steps) {
    validateToolStep(st, rawText);
  }
}

function validateObserved(obs, rawText) {
  if (!isPlainObject(obs)) throw new ValidationError("ObservedTrace must be a JSON object");
  for (const k of Object.keys(obs)) {
    if (!OBSERVED_TRACE_FIELDS.has(k)) throw new ValidationError(`unknown ObservedTrace field: ${k}`);
  }
  for (const req of OBSERVED_TRACE_FIELDS) {
    if (!(req in obs)) throw new ValidationError(`missing ObservedTrace field: ${req}`);
  }
  requireStr(obs.cassette_id, "cassette_id");
  if (!Array.isArray(obs.steps)) throw new ValidationError("ObservedTrace.steps must be a JSON array");
  for (const st of obs.steps) {
    if (!isPlainObject(st)) throw new ValidationError("ObservedStep must be a JSON object");
    for (const k of Object.keys(st)) {
      if (!OBSERVED_STEP_FIELDS.has(k)) throw new ValidationError(`unknown ObservedStep field: ${k}`);
    }
    for (const req of OBSERVED_STEP_FIELDS) {
      if (!(req in st)) throw new ValidationError(`missing ObservedStep field: ${req}`);
    }
    requireU64(st.step, "step", rawText);
    requireStr(st.call_id, "call_id");
    requireStr(st.tool, "tool");
    requireStr(st.args_json, "args_json");
    requireStr(st.response_json, "response_json");
    requireStr(st.status, "status");
    requireU64(st.http_status, "http_status", rawText);
    requireU64(st.latency_ms, "latency_ms", rawText);
    requireBool(st.ack_received, "ack_received");
    requireU64(st.response_count, "response_count", rawText);
  }
}

function validateTracePair(rawText) {
  const obj = parseJsonStrict(rawText);
  if (!isPlainObject(obj)) throw new ValidationError("input must be a JSON object");
  for (const k of Object.keys(obj)) {
    if (!TRACE_PAIR_FIELDS.has(k)) throw new ValidationError(`unknown request field: ${k}`);
  }
  if (!("cassette" in obj) || !("observed" in obj)) {
    throw new ValidationError("missing cassette or observed");
  }
  validateCassette(obj.cassette, rawText);
  validateObserved(obj.observed, rawText);
  if (obj.observed.cassette_id !== obj.cassette.cassette_id) {
    throw new ValidationError(
      `observed cassette_id ${obj.observed.cassette_id} does not match cassette ${obj.cassette.cassette_id}`
    );
  }
  return obj;
}

function validateSessionRequest(rawText) {
  const obj = parseJsonStrict(rawText);
  if (!isPlainObject(obj)) throw new ValidationError("SessionRequest must be a JSON object");
  for (const k of Object.keys(obj)) {
    if (!SESSION_REQ_FIELDS.has(k)) throw new ValidationError(`unknown request envelope field: ${k}`);
  }
  if (typeof obj.op !== "string") throw new ValidationError("missing required field: op");
  if (obj.cassette_id !== undefined && obj.cassette_id !== null) requireStr(obj.cassette_id, "cassette_id");
  if (obj.seed !== undefined && obj.seed !== null) requireU64(obj.seed, "seed", rawText);
  if (obj.rounds !== undefined && obj.rounds !== null) requireU64(obj.rounds, "rounds", rawText);
  if (obj.steps !== undefined && obj.steps !== null) {
    if (!Array.isArray(obj.steps)) throw new ValidationError("steps must be a JSON array");
    for (const st of obj.steps) validateToolStep(st, rawText);
  }
  if (obj.cassette !== undefined && obj.cassette !== null) validateCassette(obj.cassette, rawText);
  if (obj.observed !== undefined && obj.observed !== null) validateObserved(obj.observed, rawText);
  if (
    obj.cassette !== undefined &&
    obj.cassette !== null &&
    obj.observed !== undefined &&
    obj.observed !== null &&
    obj.observed.cassette_id !== obj.cassette.cassette_id
  ) {
    throw new ValidationError(
      `observed cassette_id ${obj.observed.cassette_id} does not match cassette ${obj.cassette.cassette_id}`
    );
  }
  return obj;
}

function canonOrKeep(raw) {
  try {
    return canonicalizeJsonStr(raw);
  } catch {
    return raw;
  }
}

function detectFault(expectedFault, actual, seenCallIds) {
  if (!actual.ack_received || actual.status === "lost_ack") {
    return "lost_ack";
  }
  let timeoutThreshold = DEFAULT_TIMEOUT_MS;
  if (isPlainObject(expectedFault) && expectedFault.Timeout) {
    timeoutThreshold = expectedFault.Timeout.timeout_ms;
  }
  if (
    actual.status === "timeout" ||
    actual.http_status === 504 ||
    actual.latency_ms > timeoutThreshold ||
    actual.latency_ms > DEFAULT_TIMEOUT_MS
  ) {
    return "timeout";
  }
  if (actual.http_status === 429 || actual.status === "rate_limit_429") {
    return "rate_limit_429";
  }
  if (actual.status === "malformed_json") {
    return "malformed_json";
  }
  try {
    parseJsonStrict(actual.response_json);
  } catch {
    return "malformed_json";
  }
  if (
    actual.response_count > 1 ||
    actual.status === "duplicate_response" ||
    seenCallIds.has(actual.call_id)
  ) {
    return "duplicate_response";
  }
  return null;
}

function replayTrace(cas, obs) {
  const casSteps = cas.steps;
  const obsSteps = obs.steps;
  const totalSteps = casSteps.length;
  const obsLen = obsSteps.length;

  let consumedSteps = 0;
  let faultsCaught = 0;
  const diffs = [];
  const faultClasses = [];
  const seenCallIds = new Set();

  for (let idx = 0; idx < totalSteps; idx++) {
    const exp = casSteps[idx];
    const argsCanon = canonOrKeep(exp.args_json);
    const respCanon = canonOrKeep(exp.response_json);
    const stepIndex = exp.step;
    const expCallId = exp.call_id;
    const tool = exp.tool;

    if (idx < obsLen) {
      const actual = obsSteps[idx];
      consumedSteps++;
      const faultCls = detectFault(exp.fault, actual, seenCallIds);
      seenCallIds.add(actual.call_id);
      if (faultCls !== null) {
        faultsCaught++;
        if (!faultClasses.includes(faultCls)) faultClasses.push(faultCls);
        const diffKind = faultCls === "duplicate_response" ? "duplicate_response" : "fault_detected";
        diffs.push({
          step: stepIndex,
          kind: diffKind,
          detail: `detected ${faultCls} on step ${stepIndex} (${tool})`,
        });
      } else if (actual.step !== stepIndex) {
        diffs.push({
          step: stepIndex,
          kind: "order_mismatch",
          detail: `expected step ${stepIndex}, got ${actual.step}`,
        });
      } else if (actual.call_id !== expCallId) {
        diffs.push({
          step: stepIndex,
          kind: "order_mismatch",
          detail: `expected call_id ${expCallId}, got ${actual.call_id}`,
        });
      } else if (actual.tool !== tool) {
        diffs.push({
          step: stepIndex,
          kind: "tool_mismatch",
          detail: `expected tool ${tool}, got ${actual.tool}`,
        });
      } else if (canonOrKeep(actual.args_json) !== argsCanon) {
        diffs.push({
          step: stepIndex,
          kind: "args_mismatch",
          detail: `arguments mismatch at step ${stepIndex} (${tool})`,
        });
      } else if (canonOrKeep(actual.response_json) !== respCanon) {
        diffs.push({
          step: stepIndex,
          kind: "response_mismatch",
          detail: `response mismatch at step ${stepIndex} (${tool})`,
        });
      } else if (actual.status !== "ok") {
        faultsCaught++;
        if (!faultClasses.includes(actual.status)) faultClasses.push(actual.status);
        diffs.push({
          step: stepIndex,
          kind: "fault_detected",
          detail: `unexpected observed status ${actual.status} at step ${stepIndex}`,
        });
      }
    } else {
      diffs.push({
        step: stepIndex,
        kind: "missing_step",
        detail: `missing observed step at index ${stepIndex} (${tool})`,
      });
    }
  }

  const extraSteps = obsLen > totalSteps ? obsLen - totalSteps : 0;
  for (let j = totalSteps; j < obsLen; j++) {
    const extra = obsSteps[j];
    const dupExtra = seenCallIds.has(extra.call_id);
    seenCallIds.add(extra.call_id);
    if (dupExtra || extra.response_count > 1 || extra.status === "duplicate_response") {
      faultsCaught++;
      if (!faultClasses.includes("duplicate_response")) faultClasses.push("duplicate_response");
      diffs.push({
        step: extra.step,
        kind: "duplicate_response",
        detail: `duplicate response at extra step index ${j} (${extra.tool})`,
      });
    } else {
      diffs.push({
        step: extra.step,
        kind: "extra_step",
        detail: `unexpected extra step at index ${j} (${extra.tool})`,
      });
    }
  }

  let verdict = "PASS";
  if (faultsCaught > 0 || faultClasses.length > 0) {
    verdict = "FAULT";
  } else if (diffs.length > 0 || consumedSteps !== totalSteps || extraSteps > 0) {
    verdict = "FAIL";
  }

  return {
    version: SCHEMA_VERSION,
    cassette_id: cas.cassette_id,
    verdict,
    expected_steps: totalSteps,
    consumed_steps: consumedSteps,
    faults_detected: faultsCaught,
    fault_classes: faultClasses,
    diffs,
  };
}

function writeLine(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function runSession() {
  const rl = readline.createInterface({
    input: process.stdin,
    crlfDelay: Infinity,
  });
  rl.on("line", (line) => {
    if (Buffer.byteLength(line, "utf8") > MAX_INPUT_BYTES) {
      writeLine({ ok: false, exit_code: 2, error: `session line exceeds ${MAX_INPUT_BYTES} byte limit` });
      return;
    }
    try {
      const req = validateSessionRequest(line);
      if (req.op === "replay") {
        if (!req.cassette || !req.observed) {
          throw new ValidationError("missing required field: cassette/observed");
        }
        const rec = replayTrace(req.cassette, req.observed);
        const code = rec.verdict === "PASS" ? 0 : 1;
        writeLine({ ok: code === 0, exit_code: code, result: rec });
      } else {
        writeLine({ ok: false, exit_code: 2, error: `unknown op: ${req.op}` });
      }
    } catch (err) {
      writeLine({ ok: false, exit_code: 2, error: err.message });
    }
  });
}

function runOneshot(subcmd) {
  if (subcmd !== "replay") {
    writeLine({ ok: false, exit_code: 2, error: `unknown subcommand: ${subcmd}` });
    process.exit(2);
  }
  const buf = fs.readFileSync(0);
  if (buf.length > MAX_INPUT_BYTES) {
    writeLine({ ok: false, exit_code: 2, error: `input exceeds ${MAX_INPUT_BYTES} byte limit` });
    process.exit(2);
  }
  try {
    const pair = validateTracePair(buf.toString("utf8"));
    const rec = replayTrace(pair.cassette, pair.observed);
    const code = rec.verdict === "PASS" ? 0 : 1;
    writeLine(rec);
    process.exit(code);
  } catch (err) {
    writeLine({ ok: false, exit_code: 2, error: err.message });
    process.exit(2);
  }
}

const args = process.argv.slice(2);
if (args.length !== 1) {
  writeLine({ ok: false, exit_code: 2, error: "expected 1 argument (replay|--session)" });
  process.exit(2);
}
if (args[0] === "--session") {
  runSession();
} else {
  runOneshot(args[0]);
}

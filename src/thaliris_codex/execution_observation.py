"""Deliver a packaged tool helper through the pinned console, without activation.

Retrieval is read-only. Selection flags describe an already authorized operation;
they do not authenticate an actor or grant execution or cancellation authority.
"""
from hashlib import sha256


# Canonical JS is pinned with this Python module. The repo JS is generated.
TOOL_SOURCE = r'''async function waitOwnedCommand(tools, args, {onProgress, maxBufferedChars = 16384, signal} = {}, trace) {
  let session, progressError;
  let output = "", truncated = false, observations = 0;
  const invalidCount = n => n !== undefined && (!Number.isSafeInteger(n) || n < 0);
  const state = () => ({output, truncated, observations, semantic_done: false});
  try {
    if (!Number.isSafeInteger(maxBufferedChars) || maxBufferedChars < 1)
      throw Error("Positive bounded output size required");
    if (signal?.aborted)
      return {status: "INTERVENTION_REQUIRED", reason: "cancelled before launch",
        observations, semantic_done: false};
    let limit = args.max_output_tokens;
    let result = await tools.exec_command(args);
    while (true) {
      observations++;
      trace?.push(result);
      const {session_id, exit_code, status, output: chunk = "", original_token_count: tokens} = result;
      if (Number.isInteger(session_id)) session ??= session_id;
      if (session !== undefined && session_id !== undefined && session_id !== session)
        throw Error("Owned session changed");
      if (trace && typeof result.output !== "string") throw Error("Missing tool output");
      output += chunk;
      if (output.length > maxBufferedChars) {
        output = output.slice(-maxBufferedChars);
        truncated = true;
      }
      if (result.isError || result.error || ["UNKNOWN", "ERROR", "NOT_FOUND"].includes(status))
        throw Error("Tool observation error: " + String(result.error ?? status));
      if (trace) {
        if (result.truncated || result.cancelled || result.timed_out || result.aborted || result.signal ||
            (status != null && status !== (exit_code == null ? "RUNNING" : "TERMINAL")) ||
            invalidCount(session) || invalidCount(tokens) ||
            (session_id != null && exit_code != null))
          throw Error("Unexpected tool observation");
        if (truncated || tokens > limit || /Warning: truncated output|\u2026\d+ tokens truncated\u2026/.test(chunk))
          throw Error("Incomplete output; inspect original evidence");
      }
      if (onProgress && chunk) {
        try { await onProgress(chunk); }
        catch (error) { progressError = errorText(error); }
      }
      if (exit_code != null) {
        if (!Number.isInteger(exit_code)) throw Error("Invalid terminal exit code");
        return {...state(), status: "TERMINAL", exit_code, progress_error: progressError};
      }
      if (!Number.isInteger(session_id)) throw Error("Missing owned session; liveness UNKNOWN");
      if (signal?.aborted || progressError)
        return {...state(), status: "INTERVENTION_REQUIRED", reason: progressError ?? "cancellation requested",
          session_id, recovery: "use exact durable cancel; reconcile original session"};
      limit = args.max_output_tokens ?? 1000;
      result = await tools.write_stdin({session_id, chars: "", yield_time_ms: 300000, max_output_tokens: limit});
    }
  } catch (error) {
    return {...state(), status: "UNKNOWN", reason: errorText(error), session_id: session,
      recovery: "inspect durable receipt; reconcile original session"};
  }
}

function errorText(error) {
  try { return String(error) || "Unknown error"; } catch { return "Unknown error"; }
}

async function observeOwnedCommand(tools, args, options = {}) {
  if (options.expectedLong === true && options.finite === true &&
      options.noninteractive === true && args.tty !== true && typeof tools.write_stdin === "function")
    return {mode: "OWNED_WAIT", ...await waitOwnedCommand(tools, args, options)};
  return {mode: "NATIVE", observation: await tools.exec_command(args), semantic_done: false};
}

function wholeOutput(expect) {
  if (typeof expect === "string") return value => value === expect;
  if (!(expect instanceof RegExp)) throw Error("Expected string or RegExp");
  const pattern = new RegExp("^(?:" + expect.source + ")(?![\\s\\S])", expect.flags);
  return value => pattern.exec(value)?.index === 0;
}

function requireTools(tools) {
  if (typeof tools.exec_command !== "function" || typeof tools.write_stdin !== "function")
    throw Error("Need native wait tools");
}

function command(args) {
  if (typeof args.cmd !== "string" || !args.cmd.trim() || args.tty)
    throw Error("Need a noninteractive cmd");
  return args;
}

async function runStep(tools, args, {signal, maxBufferedChars}, evidence) {
  const trace = [];
  evidence.push(trace);
  const {status, exit_code, observations, output = "", reason, session_id, recovery} =
    await waitOwnedCommand(tools, args, {signal, maxBufferedChars}, trace);
  const row = {status, exit_code, observations, session_id, reason, recovery};
  if (signal?.aborted) row.reason ??= "Cancellation requested";
  return {output, row};
}

async function runOwnedChecks(tools, checks, options = {}) {
  const independent = options.independent === true;
  requireTools(tools);
  if (!Array.isArray(checks) || !checks.length) throw Error("Need checks");
  const plan = Array.from(checks, ({expect, exception, ...args}) => {
    const step = {args: command(args), matches: wholeOutput(expect)};
    if (exception === undefined) return step;
    const code = exception?.exit_code;
    if (!independent || !Number.isSafeInteger(code) || code <= 0)
      throw Error("Exception requires independent checks and positive exit_code");
    const matches = wholeOutput(exception.expect);
    if (matches("")) throw Error("Need nonempty exception output");
    step.isException = (exit, value) => exit === code && value.trim() && matches(value);
    return step;
  });
  const summary = {steps: [], semantic_done: false};
  const evidence = [];
  const report = {matched: 0, planned: plan.length, semantic_done: false};
  if (independent) report.exceptions = [];
  for (const [index, {args, matches, isException}] of plan.entries()) {
    const {output, row} = await runStep(tools, args, options, evidence);
    const {exit_code} = row;
    const chars = output.length;
    summary.steps.push(row);
    if (chars <= 256) row.output = output;
    else Object.assign(row, {chars, tail: output.slice(-256)});
    if (row.status === "TERMINAL" && !row.reason) {
      if (exit_code === 0 && matches(output)) {
        row.matched = true;
        report.matched++;
        continue;
      }
      if (isException?.(exit_code, output) && !matches(output)) {
        const preview = chars <= 512 ? {output} :
          {chars, head: output.slice(0, 256), tail: row.tail};
        report.exceptions.push({index, exit_code, ...preview});
        continue;
      }
    }
    row.reason ??= exit_code ? "Nonzero exit" : "Unexpected output; review evidence";
    summary.stopped_at = report.stopped_at = index;
    report.observation = row;
    break;
  }
  return withEvidence(report, evidence, independent ? report : {summary});
}

function sameData(a, b) {
  if (Object.is(a, b)) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object" ||
      Object.getPrototypeOf(a) !== Object.getPrototypeOf(b)) return false;
  const keys = Reflect.ownKeys(a);
  return keys.length === Reflect.ownKeys(b).length &&
    keys.every(k => Object.hasOwn(b, k) && sameData(a[k], b[k]));
}

function withEvidence(report, evidence, inline = report) {
  try {
    if (typeof store === "function" && typeof load === "function") {
      const key = "checks-" + Date.now() + "-" + Math.random();
      store(key, JSON.parse(JSON.stringify(evidence)));
      if (sameData(evidence, load(key))) return {...report, evidence_key: key};
    }
  } catch { /* return originals inline */ }
  return {...inline, evidence};
}

async function runOwnedSteps(tools, program, options = {}) {
  const evidence = [];
  const report = fields => withEvidence({steps: evidence.length, semantic_done: false, ...fields}, evidence);
  try {
    requireTools(tools);
    if (Object.prototype.toString.call(program) !== "[object GeneratorFunction]")
      throw Error("Need a synchronous generator function");
    const steps = program();
    let output;
    while (!options.signal?.aborted) {
      const {done, value} = steps.next(output);
      if (options.signal?.aborted) break;
      if (done) return report({status: "RETURNED", result: value});
      const args = command(typeof value === "string" ? {cmd: value} : {...value});
      const {row, output: next} = await runStep(tools, args, options, evidence);
      if (row.status !== "TERMINAL" || row.exit_code !== 0 || row.reason) {
        row.reason ??= "Nonzero exit";
        return report({status: "STOPPED", failure: {stopped_at: evidence.length - 1, ...row}});
      }
      output = next;
    }
    throw Error("Cancellation requested");
  } catch (error) {
    return report({status: "STOPPED", failure: {reason: errorText(error)}});
  }
}

if (typeof module !== "undefined")
  module.exports = {waitOwnedCommand, observeOwnedCommand, runOwnedChecks, runOwnedSteps};
'''


INSTRUCTIONS = (
    "Use an existing check or a small native loop when it already handles the work. "
    "For owned finite noninteractive waits or a sequence needing stop-on-surprise and "
    "recoverable evidence, fetch `<installed pinned runner> execution-wait --tool-source` "
    "inside functions.exec. Use `observeOwnedCommand` for a long command or `runOwnedChecks` "
    "for fixed checks. For known branches, `runOwnedSteps` returns complete exit-zero output "
    "to your generator. Validate it before yielding another command. Stop on surprises or when "
    "judgment is needed. Missing capability must not block authorized work. Continue only the "
    "exact running outer cell with functions.wait, requesting "
    "a supported long yield when no decision is pending. Do not relaunch its command "
    "or equate progress, timeout or tool termination with completion. Runtime "
    "interruption and automatic recovery remain UNKNOWN without direct evidence. "
)


def guide(*, include_source: bool = False) -> dict:
    source = TOOL_SOURCE
    result = {
        "ok": True,
        "authority": "NONE. Existing permissions and sandbox apply.",
        "selection": "Authorized finite noninteractive commands, one native call each.",
        "fallback": "Use native tools if unavailable. Never retry uncertain starts.",
        "usage": [
            "In functions.exec use long yields and functions.wait on that cell. Load pinned execution-wait --tool-source only on exit 0 and ok true. Choose one call.",
            "const api = new Function('module', packet.source + '; return module.exports')({});",
            "text(await api.observeOwnedCommand(tools,args,{expectedLong:true,finite:true,noninteractive:true}));",
            "text(await api.runOwnedChecks(tools,[{cmd,expect:''}]));",
            "Match whole output including newlines (string or specific RegExp). Declare exact nonempty failures only for independent checks.",
            r"text(await api.runOwnedChecks(tools,[{cmd,expect:'OK\n',exception:{exit_code:1,expect:'FAIL\n'}}],{independent:true}));",
            "matched excludes exceptions. Inspect stopped_at via load(evidence_key)[i] or inline evidence[i] (default summary and evidence).",
            "text(await api.runOwnedSteps(tools,function*(){return JSON.parse(yield cmd)}));",
            "Validate exit-zero output before continuing. Never yield in cleanup. Inspect RETURNED.result or STOPPED.failure.",
        ],
        "limits": {
            "output": "Single command keeps tail. Sequences stop on clipping, overflow (16384 chars), cancellation or uncertainty. For durable output use execution-wait run|github with --identity and --receipt.",
            "cancellation": "Verify termination via original session or exact durable cancel.",
            "native_children": "wait_agent separately for necessary unfinished direct children",
            "host_activation": "UNKNOWN",
            "semantic_done": False,
        },
        "source_sha256": sha256(source.encode()).hexdigest(),
    }
    if include_source:
        result["source"] = source
    return result

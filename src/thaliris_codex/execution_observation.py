"""Deliver a packaged tool helper through the pinned console, without activation.

Retrieval is read-only. Selection flags describe an already authorized operation;
they do not authenticate an actor or grant execution or cancellation authority.
"""
from hashlib import sha256


# Canonical JS is pinned with this Python module. The repo JS is generated.
TOOL_SOURCE = r'''/* Tool-layer adapter, not a model/agent runtime. No timers, detached promises or
 * collaboration tools. Embed this function in functions.exec's JS isolate. */
async function waitOwnedCommand(tools, args, options = {}, trace) {
  const {onProgress, maxBufferedChars = 16384, signal} = options;
  let session;
  let output = "";
  let truncated = false;
  let observations = 0;
  let progressError;
  const append = (chunk = "") => {
    output += chunk;
    if (output.length > maxBufferedChars) {
      output = output.slice(-maxBufferedChars);
      truncated = true;
    }
  };
  try {
    if (!Number.isSafeInteger(maxBufferedChars) || maxBufferedChars < 1)
      throw new Error("Positive bounded output size required");
    if (signal?.aborted)
      return {status: "INTERVENTION_REQUIRED", reason: "cancelled before launch",
        observations: 0, semantic_done: false};
    let limit = args.max_output_tokens;
    let result = await tools.exec_command(args);
    while (true) {
      observations++;
      trace?.push(result);
      if (session === undefined && Number.isInteger(result.session_id)) session = result.session_id;
      if (session !== undefined && result.session_id !== undefined && result.session_id !== session)
        throw new Error("Owned session changed");
      if (trace && typeof result.output !== "string") throw new Error("Missing tool output");
      append(result.output);
      if (result.isError || result.error || ["UNKNOWN", "ERROR", "NOT_FOUND"].includes(result.status))
        throw new Error("Tool observation error: " + String(result.error ?? result.status));
      if (trace) {
        // New metadata does not invalidate an otherwise usable observation.
        if (result.truncated || result.cancelled || result.timed_out || result.aborted ||
          (result.status != null && result.status !== (result.exit_code == null ? "RUNNING" : "TERMINAL")) ||
          (session !== undefined && (!Number.isSafeInteger(session) || session < 0)) ||
          (result.original_token_count !== undefined &&
            (!Number.isSafeInteger(result.original_token_count) || result.original_token_count < 0)) ||
          (result.session_id != null && result.exit_code != null))
          throw new Error("Unexpected tool observation");
        if (truncated || result.original_token_count > limit ||
            /Warning: truncated output|\u2026\d+ tokens truncated\u2026/.test(result.output))
          throw new Error("Incomplete output; inspect original evidence");
      }
      if (onProgress && result.output) {
        try { await onProgress(result.output); }
        catch (error) { progressError = String(error); }
      }
      if (result.exit_code !== undefined && result.exit_code !== null) {
        if (!Number.isInteger(result.exit_code)) throw new Error("Invalid terminal exit code");
        return {status: "TERMINAL", exit_code: result.exit_code, output,
          truncated, observations, progress_error: progressError, semantic_done: false};
      }
      if (!Number.isInteger(result.session_id)) throw new Error("Missing owned session; liveness UNKNOWN");
      if (signal?.aborted || progressError) {
        // No guessed PID, thread resume, new command or process-wide kill.
        return {status: "INTERVENTION_REQUIRED", reason: progressError ?? "cancellation requested",
          session_id: session, output, truncated, observations, semantic_done: false,
          recovery: "use the operation's exact durable cancellation request; reconcile original tool session"};
      }
      limit = args.max_output_tokens ?? 1000;
      result = await tools.write_stdin({session_id: session, chars: "",
        yield_time_ms: 300000, max_output_tokens: limit});
    }
  } catch (error) {
    return {status: "UNKNOWN", reason: String(error), session_id: session,
      output, truncated, observations, semantic_done: false,
      recovery: "inspect durable receipt; reconcile original tool session manually"};
  }
}
// Selection is operational metadata, never task/actor authority. Only a fresh
// exec result establishes this helper's session; there is no attach-by-ID API.
async function observeOwnedCommand(tools, args, options = {}) {
  const selected = options.expectedLong === true && options.finite === true &&
    options.noninteractive === true && args.tty !== true &&
    typeof tools.write_stdin === "function";
  if (!selected) {
    // Preserve native interaction and permissions. Never retry an uncertain start.
    return {mode: "NATIVE", observation: await tools.exec_command(args), semantic_done: false};
  }
  return {mode: "OWNED_WAIT", ...await waitOwnedCommand(tools, args, options)};
}
function wholeOutput(expect) {
  if (typeof expect === "string") return value => value === expect;
  if (!(expect instanceof RegExp)) throw Error("Need an exact string or RegExp expect");
  const pattern = new RegExp("^(?:" + expect.source + ")(?![\\s\\S])", expect.flags);
  return value => pattern.exec(value)?.index === 0;
}
// Each step is a pre-authorized finite noninteractive command. Dependencies
// stop on the first failure. Only independent checks may report known defects.
async function runOwnedChecks(tools, checks, {signal, maxBufferedChars, independent = false} = {}) {
  if (!Array.isArray(checks) || !checks.length || typeof tools.exec_command !== "function" ||
      typeof tools.write_stdin !== "function") throw Error("Need checks and native wait tools");
  const plan = Array.from(checks, ({expect, exception, ...args}) => {
    if (typeof args.cmd !== "string" || !args.cmd.trim() || args.tty)
      throw Error("Need a noninteractive cmd");
    const step = {args, matches: wholeOutput(expect)};
    if (exception !== undefined) {
      const code = exception?.exit_code;
      if (independent !== true || !Number.isSafeInteger(code) || code <= 0)
        throw Error("Only independent checks may declare a specific positive exception exit_code");
      const matches = wholeOutput(exception.expect);
      if (matches("")) throw Error("Need a specific, nonempty exception output");
      step.isException = (exit, value) => exit === code && value.trim() && matches(value);
    }
    return step;
  });
  const summary = {steps: [], semantic_done: false};
  const evidence = [];
  const exceptions = [];
  for (const {args, matches, isException} of plan) {
    const trace = [];
    evidence.push(trace);
    const {status, exit_code, observations, output = "", reason, session_id, recovery} =
      await waitOwnedCommand(tools, args, {signal, maxBufferedChars}, trace);
    const row = {status, exit_code, observations, session_id, reason, recovery};
    summary.steps.push(row);
    if (output.length <= 256) row.output = output;
    else Object.assign(row, {chars: output.length, tail: output.slice(-256)});
    const index = evidence.length - 1;
    if (status === "TERMINAL" && !signal?.aborted) {
      if (exit_code === 0 && matches(output)) {
        row.matched = true;
        continue;
      }
      if (isException?.(exit_code, output) && !matches(output)) {
        // Keep early diagnostics visible even when a tool ends with boilerplate.
        const preview = output.length <= 512 ? {output} :
          {chars: output.length, head: output.slice(0, 256), tail: row.tail};
        exceptions.push({index, exit_code, ...preview});
        continue;
      }
    }
    row.reason ??= exit_code !== 0 && !(independent && signal?.aborted) ? "Nonzero exit" :
      signal?.aborted ? "Cancellation requested" : "Unexpected output; review evidence";
    summary.stopped_at = index;
    break;
  }
  const stopped = summary.stopped_at;
  const report = {matched: (stopped ?? evidence.length) - exceptions.length, planned: plan.length,
    ...(independent === true ? {exceptions} : {}),
    ...(stopped === undefined ? {} : {stopped_at: stopped, observation: summary.steps[stopped]}),
    semantic_done: false};
  // The native isolate can keep the original tool returns across calls.
  // No store (or a full one)? Give the caller the evidence directly.
  if (typeof store === "function" && typeof load === "function") {
    const key = "checks-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
    try {
      store(key, evidence);
      return {...report, evidence_key: key};
    } catch { /* preserve all observations without retrying any command */ }
  }
  return independent === true ? {...report, evidence} : {summary, evidence};
}
if (typeof module !== "undefined") module.exports = {waitOwnedCommand, observeOwnedCommand, runOwnedChecks};
'''


INSTRUCTIONS = (
    "Use an existing check or a small native loop when it already handles the work. "
    "For owned finite noninteractive waits or a sequence needing stop-on-surprise and "
    "recoverable evidence, fetch `<installed pinned runner> execution-wait --tool-source` "
    "inside functions.exec. Use observeOwnedCommand or runOwnedChecks. For independent "
    "checks, collect declared exceptions together. Keep judgment "
    "and exceptions visible. Missing capability must not block authorized work. Continue only the "
    "exact running outer cell with functions.wait, requesting "
    "a supported long yield when no decision is pending. Do not relaunch its command "
    "or equate progress, timeout or tool termination with completion. Runtime "
    "interruption and automatic recovery remain UNKNOWN without direct evidence. "
)


def guide(*, include_source: bool = False) -> dict:
    source = TOOL_SOURCE
    result = {
        "ok": True,
        "authority": "NONE; existing role, task, permissions and sandbox still apply",
        "selection": "Owned finite noninteractive long command or sequence of pre-decided checks. Keep each authorized command a separate native call.",
        "fallback": "Use native tools for other work or unavailable helper. Never relaunch after an uncertain start.",
        "usage": [
            "In functions.exec, request a supported long outer yield via its first-line pragma.",
            "Read JSON from `<installed pinned runner> execution-wait --tool-source` using tools.exec_command. Require exit_code 0 and ok true before loading source. An old runner may reject this command; use the native tool then.",
            "For checks with no intervening decision, use the following two lines. For a single long command use observeOwnedCommand instead.",
            "const run = new Function(packet.source + '; return runOwnedChecks;')();",
            "text(await run(tools,[{cmd:'git diff --check',expect:''},{cmd:'git diff --cached --check',expect:''}]));",
            "Use only authorized steps. expect matches the entire output (exact string or specific RegExp including line endings). By default a nonzero exit, mismatch, cancellation or uncertainty stops the sequence. Use text(load(evidence_key)[i]) to inspect step i (zero-based) in this session. Without store/load the sequence returns summary and evidence.",
            "For independent checks only, collect known counterexamples for one revision. Declare each precise nonempty diagnostic and its positive exit code. Never use catch-all patterns.",
            r"text(await run(tools, checks.map(cmd => ({cmd,expect:'OK\n',exception:{exit_code:1,expect:/FAIL [a-z]+\n/}})), {independent:true}));",
            "matched counts normal outputs only. exceptions gives each index, exit_code and output (head and tail over 512 chars). Inspect evidence_key or inline evidence. Any undeclared result, cancellation or uncertainty stops at stopped_at. No result grants acceptance.",
            "const observeOwnedCommand = new Function(packet.source + '; return observeOwnedCommand;')();",
            "text(await observeOwnedCommand(tools, authorizedExecArgs, {expectedLong:true, finite:true, noninteractive:true}));",
            "If the Host yields a running cell, functions.wait only that exact cell; explicitly request a supported long yield. No automatic Desktop continuation is claimed.",
            "For durable output use execution-wait run|github|inspect|cancel with --identity and --receipt. For a selected GitHub Actions attempt, prefer execution-wait github over gh run watch. It retries transient reads without rerunning CI. Wrap the foreground command with this helper.",
        ],
        "limits": {
            "output": "Single command keeps a bounded tail. Checks retain the original tool returns and stop on the first surprise, clipping or buffer overflow (default 16384 chars). Use durable receipts for large output or sharing.",
            "cancellation": "stopping the JS cell does not prove external termination; use original native session or exact durable cancel and verify outcome",
            "native_children": "wait_agent only for necessary unfinished direct native dependencies; not wrapped here",
            "host_activation": "UNKNOWN; source retrieval proves no profile reload",
            "semantic_done": False,
        },
        "source_sha256": sha256(source.encode()).hexdigest(),
    }
    if include_source:
        result["source"] = source
    return result

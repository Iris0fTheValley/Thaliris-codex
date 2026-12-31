const assert = require("node:assert/strict");
const {waitOwnedCommand, observeOwnedCommand, runOwnedChecks, runOwnedSteps} = require("../tools/owned_tool_wait.js");

async function testSteps() {
  const probe = {cmd: "probe", workdir: "with spaces", max_output_tokens: 20};
  const start = {session_id: 27, output: '{"ready":'};
  const end = {exit_code: 0, output: "true}"};
  const ok = {exit_code: 0, output: "42\r\n"};
  const script = (...queue) => {
    const launches = [], waits = [];
    function read() {
      const value = queue.shift();
      if (value instanceof Error) throw value;
      return value;
    }
    return {launches, waits, exec_command(args) { launches.push(args); return read(); },
      write_stdin(args) { waits.push(args); return read(); }};
  };
  function* branch() {
    if (JSON.parse(yield probe).ready !== true) return "inspect";
    return Number(yield "next");
  }
  const t = script(start, end, ok);
  const result = await runOwnedSteps(t, branch);
  assert.deepEqual(t.launches, [probe, {cmd: "next"}]);
  assert.deepEqual(t.waits, [{session_id: 27, chars: "", yield_time_ms: 300000, max_output_tokens: 20}]);
  assert.deepEqual(result, {steps: 2, status: "RETURNED", result: 42, semantic_done: false,
    evidence: [[start, end], [ok]]});
  const changed = script({...ok, output: '{"ready":false}'});
  assert.equal((await runOwnedSteps(changed, branch)).result, "inspect");
  assert.deepEqual(changed.launches, [probe]);
  const kept = new Map();
  global.store = (key, value) => kept.set(key, value);
  global.load = key => kept.get(key);
  try {
    const compact = await runOwnedSteps(script(start, end, ok), branch);
    assert.deepEqual(load(compact.evidence_key), result.evidence);
    global.load = () => undefined;
    const lost = script(start, end, start, new Error("lost wait"));
    const r = await runOwnedSteps(lost, branch);
    stopped(r);
    assert.equal(r.failure.stopped_at, 1);
    assert.equal(r.failure.session_id, 27);
    assert.deepEqual(r.evidence, [[start, end], [start]]);
    assert.deepEqual(lost.launches, [probe, {cmd: "next"}]);
  } finally {
    delete global.store;
    delete global.load;
  }

  function* guarded() {
    try { yield probe; yield "after"; }
    catch { yield "caught"; }
    finally { yield "cleanup"; }
  }
  function stopped(r) {
    assert.equal(r.status, "STOPPED");
    assert.ok(r.failure.reason);
    assert.equal(r.semantic_done, false);
    assert.ok(!("result" in r));
  }
  for (const queue of [
    [{...ok, exit_code: 7}], [{...ok, status: "RUNNING"}], [{...ok, signal: "SIGTERM"}],
    [{...ok, original_token_count: 21}], [{...ok, truncated: true}], [{...ok, timed_out: true}],
    [{exit_code: 0}], [null], [new Error("unknown launch")], [start, new Error("lost wait")],
    [start, {...start, session_id: 28}], [start, {status: "NOT_FOUND", output: ""}],
    [start, {...end, exit_code: 1}], [start, {...end, output: "…12 tokens truncated…"}],
  ]) {
    const native = script(...queue);
    const r = await runOwnedSteps(native, guarded);
    stopped(r);
    assert.equal(r.failure.stopped_at, 0);
    assert.deepEqual(native.launches, [probe]);
    assert.equal(native.waits.length, queue.length - 1);
    assert.deepEqual(r.evidence, [queue.filter(v => !(v instanceof Error))]);
    if (queue.length === 2 && r.failure.status === "UNKNOWN") assert.equal(r.failure.session_id, 27);
  }
  const clipped = await runOwnedSteps(script(start, end), guarded, {maxBufferedChars: 10});
  stopped(clipped);
  assert.deepEqual(clipped.evidence, [[start, end]]);
  const invalid = {...ok, output: "bad JSON"};
  const parse = await runOwnedSteps(script(invalid), branch);
  stopped(parse);
  assert.match(parse.failure.reason, /SyntaxError/);
  assert.deepEqual(parse.evidence, [[invalid]]);
  const thrown = await runOwnedSteps(script(ok), function* () { yield probe; throw Object.create(null); });
  stopped(thrown);
  assert.deepEqual(thrown.evidence, [[ok]]);
  const never = script(ok);
  for (const program of [async function* () {yield probe;}, function* () {yield " ";},
    function* () {yield {...probe, tty: true};}]) stopped(await runOwnedSteps(never, program));
  stopped(await runOwnedSteps(never, guarded, {signal: {aborted: true}}));
  assert.deepEqual(never.launches, []);
  for (const response of [start, ok]) {
    const signal = {aborted: false};
    const cancelled = await runOwnedSteps({
      exec_command() {signal.aborted = true; return response;}, write_stdin: assert.fail
    }, guarded, {signal});
    stopped(cancelled);
    assert.deepEqual(cancelled.evidence, [[response]]);
    if (response === start) assert.equal(cancelled.failure.session_id, 27);
  }
}

async function testIndependentChecks() {
  const options = {independent: true};
  const exception = {exit_code: 1, expect: /(?:OK|missing [a-z]+)\r?\n/m};
  const checks = ["one", "two", "three", "four"].map(cmd => ({cmd, expect: /OK\r?\n/, exception}));
  const first = {exit_code: 1, output: "missing name\n"};
  const ok = {exit_code: 0, output: "OK\n"};
  const start = {session_id: 17, output: "missing "};
  const end = {exit_code: 1, output: "date\r\n"};
  const launches = [];
  const queue = [first, ok, start, ok];
  const tools = {
    exec_command: async args => { launches.push(args); return queue.shift(); },
    write_stdin: async () => end,
  };
  // Invalid or implicit exceptions cannot authorize a partial launch.
  await assert.rejects(runOwnedChecks(tools, checks));
  for (const invalid of [null, {exit_code: 1}, {expect: "missing"}, {...exception, exit_code: 0},
    {...exception, exit_code: -1}, {...exception, exit_code: "1"}, {...exception, expect: /.*/}])
    await assert.rejects(runOwnedChecks(tools, [checks[0], {...checks[1], exception: invalid}], options));
  assert.deepEqual(launches, []);
  const result = await runOwnedChecks(tools, checks, options);
  assert.deepEqual(launches, checks.map(({cmd}) => ({cmd})));
  assert.deepEqual(result, {matched: 2, planned: 4, semantic_done: false,
    exceptions: [{index: 0, ...first}, {index: 2, exit_code: 1, output: "missing date\r\n"}],
    evidence: [[first], [ok], [start, end], [ok]]});

  // A plausible diagnosis alone cannot excuse an unknown or inconsistent observation.
  for (const surprise of [
    {...first, exit_code: 2}, {...first, exit_code: 0}, {...first, output: "OK\n"},
    {...first, output: "warning\nmissing name\n"}, {...first, output: "missing name\nwarning"},
    {...first, status: "UNKNOWN"}, {...first, cancelled: true}, {...first, aborted: true},
    {...first, timed_out: true}, {...first, truncated: true}, {...first, isError: true},
    {...first, error: "lost session"}, {exit_code: 1}, {output: first.output},
  ]) {
    queue.push(first, surprise);
    const stopped = await runOwnedChecks(tools, checks, options);
    assert.equal(stopped.stopped_at, 1);
    assert.equal(stopped.matched, 0);
    assert.equal(stopped.semantic_done, false);
    assert.ok(stopped.observation.reason);
    assert.deepEqual(stopped.exceptions, [{index: 0, ...first}]);
    assert.deepEqual(stopped.evidence, [[first], [surprise]]);
  }
  const signal = {aborted: false};
  const cancelled = await runOwnedChecks({...tools, exec_command: async () => {
    signal.aborted = true;
    return first;
  }}, checks, {...options, signal});
  assert.equal(cancelled.stopped_at, 0);
  assert.deepEqual(cancelled.exceptions, []);
  assert.match(cancelled.observation.reason, /Cancellation/);

  const long = {exit_code: 1, output: "missing " + "x".repeat(600) + "\n"};
  const kept = new Map();
  global.store = (k, v) => kept.set(k, v);
  global.load = k => kept.get(k);
  try {
    queue.push(long, ok, ok, ok);
    const compact = await runOwnedChecks(tools, checks, options);
    assert.equal(compact.matched, 3);
    assert.equal(compact.exceptions[0].head, long.output.slice(0, 256));
    assert.equal(compact.exceptions[0].tail, long.output.slice(-256));
    assert.equal(compact.exceptions[0].chars, long.output.length);
    assert.deepEqual(load(compact.evidence_key), [[long], [ok], [ok], [ok]]);
    global.store = () => {throw Error("full");};
    queue.push(ok, ok, ok, ok);
    const fallback = await runOwnedChecks(tools, checks, options);
    assert.deepEqual(fallback, {matched: 4, planned: 4, semantic_done: false,
      exceptions: [], evidence: [[ok], [ok], [ok], [ok]]});
  } finally {
    delete global.store;
    delete global.load;
  }
}

async function testChecks() {
  const first = {cmd: "check", workdir: "dir with spaces", sandbox_permissions: "use_default",
    max_output_tokens: 42};
  const steps = [{...first, expect: /ok|ok\r?\n/}, {cmd: "quiet", expect: ""}];
  const start = {session_id: 3, output: "o"};
  const end = {exit_code: 0, output: "k\r\n"};
  const silent = {exit_code: 0, output: ""};
  const launches = [];
  const native = {
    exec_command: async args => {
      launches.push(args);
      return launches.length === 1 ? start : silent;
    },
    write_stdin: async args => {
      assert.deepEqual(args, {session_id: 3, chars: "", yield_time_ms: 300000, max_output_tokens: 42});
      return end;
    },
  };
  // Invalid plans are rejected before even the first command starts.
  for (const bad of [[], [steps[0], {cmd: "no expectation"}], [{...steps[0], tty: true}]])
    await assert.rejects(runOwnedChecks(native, bad));
  await assert.rejects(runOwnedChecks({exec_command: native.exec_command}, steps));
  assert.deepEqual(launches, []);
  const batch = await runOwnedChecks(native, steps);
  assert.deepEqual(launches, [first, {cmd: "quiet"}]);
  assert.deepEqual(batch.evidence, [[start, end], [silent]]);
  assert.equal(batch.summary.semantic_done, false);
  assert.equal(batch.summary.stopped_at, undefined);
  assert.deepEqual(batch.summary.steps.map(s => [s.matched, s.observations, s.output]),
    [[true, 2, "ok\r\n"], [true, 1, ""]]);

  const kept = new Map();
  global.store = (k, v) => kept.set(k, v);
  global.load = k => kept.get(k);
  try {
    const added = {...silent, timing_ms: 30};
    const observed = {exit_code: 0, output: "warning"};
    const queue = [added, added, added, observed];
    const withStorage = {...native, exec_command: async () => queue.shift()};
    const ready = await runOwnedChecks(withStorage, [steps[1], steps[1]]);
    assert.equal(ready.matched, 2);
    assert.ok(!("evidence" in ready) && !("observation" in ready));
    const stopped = await runOwnedChecks(withStorage, [steps[1], steps[1], steps[1]]);
    assert.equal(stopped.stopped_at, 1);
    assert.equal(stopped.observation.output, "warning");
    assert.deepEqual(load(ready.evidence_key), [[added], [added]]);
    assert.deepEqual(load(stopped.evidence_key), [[added], [observed]]);
    const nested = {...added, metadata: {labels: ["A", "B"], count: 2}};
    queue.push(nested);
    const saved = await runOwnedChecks(withStorage, [steps[1]]);
    assert.deepEqual(load(saved.evidence_key), [[nested]]);
    // An abnormal value in an otherwise successful result must survive inline.
    for (const value of [undefined, -0, NaN, 4n, new Date(0), () => "ignored"]) {
      const raw = {...added, metadata: {value}};
      queue.push(raw);
      const inline = await runOwnedChecks(withStorage, [steps[1]]);
      assert.equal(inline.evidence_key, undefined);
      assert.deepEqual(inline.evidence, [[raw]]);
      assert.equal(inline.summary.steps[0].matched, true);
    }
    for (const incomplete of [{exit_code: 0, output: undefined}, {...added, original_token_count: NaN}]) {
      const r = await runOwnedChecks({...native, exec_command: async () => incomplete}, [steps[1]]);
      assert.equal(r.evidence_key, undefined);
      assert.deepEqual(r.evidence, [[incomplete]]);
      assert.equal(r.summary.stopped_at, 0);
    }
    for (const read of [() => undefined, () => [[silent]], () => {throw Error("unavailable");}]) {
      global.load = read;
      for (const independent of [false, true]) {
        queue.push(added, observed);
        const inline = await runOwnedChecks(withStorage, [steps[1]], {independent});
        assert.equal(inline.evidence_key, undefined);
        assert.deepEqual(inline.evidence, [[added]]);
        if (independent) assert.equal(inline.matched, 1);
        else assert.equal(inline.summary.steps[0].matched, true);
        assert.deepEqual(queue.splice(0), [observed]); // no replay
      }
    }
    // A store may mutate its input or silently drop a nested field.
    global.load = k => kept.get(k);
    global.store = (k, v) => {
      delete v[0][0].metadata.count;
      kept.set(k, v);
    };
    queue.push(nested);
    const mutated = await runOwnedChecks(withStorage, [steps[1]]);
    assert.equal(mutated.evidence_key, undefined);
    assert.equal(mutated.evidence[0][0].metadata.count, 2);
    global.store = () => {throw new Error("full");};
    const fallback = await runOwnedChecks({...native, exec_command: async () => silent}, [steps[1]]);
    assert.deepEqual(fallback.evidence, [[silent]]);
  } finally {
    delete global.store;
    delete global.load;
  }

  // A nonempty warning anywhere, including before a matching last line, matters.
  const guard = [{cmd: "first", expect: /^ok$/m}, steps[1]];
  for (const [result, status] of [
    [{exit_code: 0, output: "warning\nok"}, "TERMINAL"],
    [{exit_code: 0, output: "ok\n"}, "TERMINAL"],
    [{exit_code: 1, output: "ok"}, "TERMINAL"],
    [{exit_code: 0, output: "ok", status: "ABORTED"}, "UNKNOWN"],
    [{exit_code: 0, output: "ok", truncated: true}, "UNKNOWN"],
    [{exit_code: 0, output: "ok", original_token_count: "bad"}, "UNKNOWN"],
    [{session_id: -1, output: "ok"}, "UNKNOWN"],
    [{exit_code: 0, output: "ok", session_id: 9}, "UNKNOWN"],
    [{exit_code: 0, output: "ok", isError: true}, "UNKNOWN"],
    [{exit_code: 0}, "UNKNOWN"],
    [{exit_code: "0", output: ""}, "UNKNOWN"],
    [{output: "ok"}, "UNKNOWN"],
    [{exit_code: 0, output: "Warning: truncated output (original token count: 60)"}, "UNKNOWN"]
  ]) {
    let attempts = 0;
    const {summary, evidence} = await runOwnedChecks({...native,
      exec_command: async () => {attempts++; return result;}
    }, guard);
    assert.equal(attempts, 1);
    assert.deepEqual(evidence, [[result]]);
    assert.equal(summary.stopped_at, 0);
    assert.equal(summary.steps[0].status, status);
    assert.ok(summary.steps[0].reason);
    assert.ok(!summary.steps[0].matched);
  }
  let attempts = 0;
  const error = await runOwnedChecks({...native, exec_command: async () => {
    attempts++;
    throw Error("uncertain launch");
  }}, steps);
  assert.equal(attempts, 1);
  assert.equal(error.summary.steps[0].status, "UNKNOWN");
  assert.match(error.summary.steps[0].reason, /uncertain launch/);
  const changed = {session_id: 4, output: "not this session"};
  const switched = await runOwnedChecks({exec_command: async () => start,
    write_stdin: async () => changed}, steps);
  assert.deepEqual(switched.evidence, [[start, changed]]);
  assert.equal(switched.summary.steps[0].session_id, 3);
  assert.equal(switched.summary.steps[0].status, "UNKNOWN");

  const signal = {aborted: false};
  const cancel = await runOwnedChecks({...native, exec_command: async () => {
    signal.aborted = true;
    return silent;
  }}, [steps[1], steps[1]], {signal});
  assert.equal(cancel.summary.stopped_at, 0);
  assert.match(cancel.summary.steps[0].reason, /Cancellation/);
  assert.deepEqual(cancel.evidence, [[silent]]);
  const never = await runOwnedChecks(native, steps, {signal});
  assert.equal(never.summary.steps[0].observations, 0);
  assert.equal(launches.length, 2);

  const long = {exit_code: 0, output: "a".repeat(500)};
  const source = {...native, exec_command: async () => long};
  const check = [{cmd: "verbose", expect: /a{500}/}];
  const compact = await runOwnedChecks(source, check);
  assert.equal(compact.summary.steps[0].matched, true);
  assert.equal(compact.summary.steps[0].chars, 500);
  assert.ok(compact.summary.steps[0].tail.length < long.output.length);
  assert.deepEqual(compact.evidence, [[long]]);
  const overflow = await runOwnedChecks(source, [{cmd: "verbose", expect: /a{10}/}, steps[1]],
    {maxBufferedChars: 10});
  assert.equal(overflow.summary.steps[0].status, "UNKNOWN");
  assert.deepEqual(overflow.evidence, [[long]]);
}

(async () => {
  let calls = 0;
  const tools = {
    exec_command: async () => ({session_id: 17, output: "ordinary progress"}),
    write_stdin: async (args) => {
      assert.equal(args.session_id, 17);
      assert.equal(args.chars, "");
      return ++calls < 3 ? {session_id: 17, output: ""} : {exit_code: 7, output: "failed"};
    }
  };
  const result = await waitOwnedCommand(tools, {}, {maxBufferedChars: 6});
  assert.equal((await waitOwnedCommand(tools, {}, {maxBufferedChars: 0})).status, "UNKNOWN");
  assert.equal(result.status, "TERMINAL");
  assert.equal(result.exit_code, 7);
  assert.equal(result.observations, 4);
  assert.equal(result.truncated, true);
  assert.equal(result.semantic_done, false);
  assert.equal((await waitOwnedCommand({exec_command: async () => ({})}, {})).status, "UNKNOWN");
  const initialError = await waitOwnedCommand({exec_command: async () => ({session_id: 23, isError: true,
    output: "session established before tool error"})}, {});
  assert.equal(initialError.status, "UNKNOWN");
  assert.equal(initialError.session_id, 23);
  assert.match(initialError.reason, /Tool observation error/);
  assert.equal((await waitOwnedCommand({...tools, write_stdin: async () => ({session_id: 18})}, {})).status, "UNKNOWN");
  const changedError = await waitOwnedCommand({...tools, write_stdin: async () => ({session_id: 18, isError: true})}, {});
  assert.equal(changedError.status, "UNKNOWN");
  assert.equal(changedError.session_id, 17);
  assert.match(changedError.reason, /Owned session changed/);
  assert.equal((await waitOwnedCommand({...tools, write_stdin: async () => {throw Error("Host boundary");}}, {})).status, "UNKNOWN");
  assert.equal((await waitOwnedCommand({...tools, write_stdin: async () => ({session_id: 17, status: "NOT_FOUND"})}, {})).status, "UNKNOWN");
  const cancelled = await waitOwnedCommand(tools, {}, {signal: {aborted: true}});
  assert.equal(cancelled.status, "INTERVENTION_REQUIRED");
  assert.equal(cancelled.session_id, undefined);
  assert.equal(cancelled.observations, 0);
  assert.equal((await waitOwnedCommand({...tools, exec_command: async () => ({exit_code: 0})}, {})).status, "TERMINAL");
  const callbackFailure = await waitOwnedCommand({exec_command: async () => ({exit_code: 0, output: "done"})}, {},
    {onProgress: () => {throw Error("display failed");}});
  assert.equal(callbackFailure.status, "TERMINAL");
  assert.match(callbackFailure.progress_error, /display failed/);
  let launches = 0;
  const selectedTools = {
    exec_command: async args => { launches++; return {session_id: 91, output: "progress"}; },
    write_stdin: async args => { assert.equal(args.session_id, 91); return {exit_code: 0}; }
  };
  const selection = {expectedLong: true, finite: true, noninteractive: true};
  for (const options of [{}, {...selection, finite: false}, {...selection, noninteractive: false}]) {
    const fallback = await observeOwnedCommand(selectedTools, {cmd: "authorized"}, options);
    assert.equal(fallback.mode, "NATIVE");
    assert.equal(fallback.observation.session_id, 91);
  }
  assert.equal((await observeOwnedCommand(selectedTools, {tty: true}, selection)).mode, "NATIVE");
  assert.equal((await observeOwnedCommand({exec_command: selectedTools.exec_command}, {}, selection)).mode, "NATIVE");
  assert.equal((await observeOwnedCommand(selectedTools, {}, selection)).status, "TERMINAL");
  assert.equal(launches, 6);
  let failedLaunches = 0;
  const unknown = await observeOwnedCommand({exec_command: async () => {
    failedLaunches++; throw Error("uncertain launch");
  }, write_stdin: selectedTools.write_stdin}, {}, selection);
  assert.equal(unknown.status, "UNKNOWN");
  assert.equal(failedLaunches, 1);
  await testChecks();
  await testIndependentChecks();
  await testSteps();
  process.stdout.write("owned tool wait: PASS\n");
})().catch(error => {process.stderr.write(error.stack); process.exitCode = 1;});

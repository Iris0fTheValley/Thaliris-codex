// Execute the offline page's pricing functions without a browser or external packages.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('docs/model-cost.html', 'utf8');
const source = html.match(/<script id="pricing">([\s\S]+?)<\/script>/)[1];
const { models, estimate, handoffBudget, examples, compareTask, validTokens } = vm.runInNewContext(
  source + '\n({models, estimate, handoffBudget, examples, compareTask, validTokens})');
const {luna, terra, sol, astra} = models;
assert.equal(estimate(astra, 56945499, 227021, 55750784).total.toFixed(6), '1023.471840');
assert.equal(estimate(sol, 1000000, 0, 1000000).total, 2.5);
assert.equal(estimate(luna, 1000000, 0, 0).total, 2.5);
const terraEstimate = estimate(terra, 2000000, 1000000, 1000000);
assert.deepEqual(Array.from(terraEstimate.parts), [25, 1.25, 125]);
assert.equal(terraEstimate.total, 151.25);
assert.equal(estimate(astra, 2000000, 1000000, 1000000).total, 8 * terraEstimate.total);
const terraHandoff = handoffBudget(astra, terra, 2000000, 1000000, 1000000, 100, 50, 42350000);
assert.equal(terraHandoff.limit, 42350000n);
assert.equal(terraHandoff.delta, 0);
assert.equal(handoffBudget(astra, luna, 100000, 0, 5000, 70, 0, 6912500).delta, 0);
assert.equal(handoffBudget(luna, astra, 100000, 100000, 0, 100, 0, 0).limit, null);
assert.equal(handoffBudget(astra, astra, 0, 0, 0, 100, 0, 0).limit, 0n);
assert.equal(handoffBudget(astra, luna, 1e12, 0, 1e12, 100, 0, 0).limit, 474000000000000n);

// Each plan includes its own verification, retries and rereads. Cached tokens are a subset.
for (const invalid of [NaN, -1, 0.5, 1.000000001, 1e12 + 1]) assert.equal(validTokens(invalid), false);
assert.ok(validTokens(0, 0) && validTokens(1e12));
assert.equal(validTokens(51, 50), false);
for (const [key, a, s] of [
  ['efficient', 1.5, 2.13], ['repeated', 21, 7], ['cold', 21, 5.5], ['batch', 5.87, 1.4675]
]) {
  const {rows, delta} = compareTask(examples[key]);
  assert.equal(rows[0].name, astra.name);
  assert.equal(rows[1].name, sol.name);
  assert.equal(rows[0].total, a);
  assert.equal(rows[1].total, s);
  assert.ok(Math.abs(delta - (a - s)) < 1e-12);
}
const zero = {input: 0, cached: 0, output: 0};
assert.equal(compareTask({astra: zero, sol: zero}).delta, 0);
assert.equal(compareTask({astra: {...zero, output: 1}, sol: {...zero, input: 20}}).delta, 0);
assert.equal(compareTask({astra: {...zero, input: 1e12, output: 1e12}, sol: zero}).delta, 1.2e9);
// A single cached Sol token still matters on a large bill.
const large = {input: 1e12, cached: 1e12, output: 1e12};
const quarter = {input: 2.5e11, cached: 2.5e11, output: 2.5e11};
assert.equal(compareTask({astra: quarter, sol: large}).delta, 0);
assert.equal(compareTask({astra: quarter,
  sol: {...large, input: 1e12 - 1, cached: 1e12 - 1}}).delta, 0.0000025);

// Compare the exact integer cut-off with independent direct repricing on both sides.
const modelList = Object.values(models);
for (const first of modelList) for (const next of modelList) {
  for (const cached of [0, 3847, 10001]) for (const reuse of [0, 29, 100]) {
    for (const share of [1, 57, 100]) {
      const base = estimate(first, 10001, 93, cached).total;
      const moved = estimate(next, 10001, 93, 10001 * reuse / 100).total;
      const difference = extra => (moved - base) * share / 100 + extra * next.rates[0] / 1e6;
      const { limit, delta } = handoffBudget(first, next, 10001, cached, 93, share, reuse, 8000);
      assert.ok(Math.abs(delta - difference(8000)) < 1e-10);
      if (limit === null) assert.ok(difference(0) > 0);
      else {
        assert.ok(difference(Number(limit)) <= 1e-10);
        assert.ok(difference(Number(limit) + 1) > 1e-10);
      }
    }
  }
}
console.log('offline model cost: PASS');

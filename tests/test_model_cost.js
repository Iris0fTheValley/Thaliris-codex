// Execute the offline page's pricing functions without a browser or external packages.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('docs/model-cost.html', 'utf8');
const source = html.match(/<script id="pricing">([\s\S]+?)<\/script>/)[1];
const { models, estimate, handoffBudget } = vm.runInNewContext(source + '\n({models, estimate, handoffBudget})');
const [luna, sol, astra] = models;
assert.equal(estimate(astra, 56945499, 227021, 55750784).total.toFixed(6), '1023.471840');
assert.equal(estimate(sol, 1000000, 0, 1000000).total, 2.5);
assert.equal(estimate(luna, 1000000, 0, 0).total, 2.5);
assert.equal(handoffBudget(astra, luna, 100000, 0, 5000, 70, 0, 6912500).delta, 0);
assert.equal(handoffBudget(luna, astra, 100000, 100000, 0, 100, 0, 0).limit, null);
assert.equal(handoffBudget(astra, astra, 0, 0, 0, 100, 0, 0).limit, 0n);
assert.equal(handoffBudget(astra, luna, 1e12, 0, 1e12, 100, 0, 0).limit, 474000000000000n);

// Compare the exact integer cut-off with independent direct repricing on both sides.
for (const first of models) for (const next of models) {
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

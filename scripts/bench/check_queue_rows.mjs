#!/usr/bin/env node
// Check the indexed queue rows against the existing per-row calculations.
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
registerHooks({
  resolve(specifier, context, nextResolve) {
    return nextResolve(specifier === './queue-timing'
      ? new URL('../../desktop/src/lib/queue-timing.ts', import.meta.url).href
      : specifier, context);
  },
});
const baselinePath = join(mkdtempSync(join(tmpdir(), 'queue-rows-')), 'rowRun-baseline.ts');
writeFileSync(baselinePath, execFileSync('git', ['show', '9572b9ce:desktop/src/lib/rowRun.ts']));
const { rowRun, beingWorkedOn } = await import(pathToFileURL(baselinePath));
const { queueRowStates } = await import('../../desktop/src/lib/rowRun.ts');
assert.equal(typeof queueRowStates, 'function', 'queueRowStates must be exported');
const statuses = ['queued', 'starting', 'running', 'cancelling', 'failed', 'completed', 'cancelled'];
for (let trial = 0; trial < 30; trial++) {
  const jobs = Array.from({ length: 80 }, (_, i) => ({
    id: `j${i}`,
    media_id: `m${(i * 17 + trial) % 23}`,
    media_kind: i % 3 ? 'image' : 'video',
    status: statuses[(i * 13 + trial) % statuses.length],
    progress: i * 3,
    created_at: 900_000 + ((i * 287_121 + trial * 99) % 3_000_000),
    elapsed_seconds: i,
    model_label: `Model ${i % 3}`,
    error: `error ${i}`,
  }));
  const engineIds = ['j0', 'j31'];
  const activeId = 'j17';
  const map = queueRowStates(jobs, activeId, engineIds);
  for (let i = 0; i < 23; i++) {
    const id = `m${i}`;
    const state = map.get(id);
    assert.deepEqual(state.run, rowRun(jobs, id, activeId));
    assert.equal(state.worked, beingWorkedOn(jobs, id, engineIds));
    let latest;
    for (const job of jobs) {
      if (job.media_id === id && (!latest || job.created_at > latest.created_at)) latest = job;
    }
    assert.equal(state.failed, latest?.status === 'failed' ? latest : undefined);
  }
}
console.log('Indexed queue rows match the existing row calculations.');

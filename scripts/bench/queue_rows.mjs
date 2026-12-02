#!/usr/bin/env node
// Reproduce the queue row computations with 1,000 jobs, alternating both approaches.
import { registerHooks } from 'node:module';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { performance } from 'node:perf_hooks';
import { isDeepStrictEqual } from 'node:util';

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === './queue-timing') {
      return nextResolve(new URL('../../desktop/src/lib/queue-timing.ts', import.meta.url).href, context);
    }
    return nextResolve(specifier, context);
  },
});
const baselinePath = join(mkdtempSync(join(tmpdir(), 'queue-rows-')), 'rowRun-baseline.ts');
writeFileSync(baselinePath, execFileSync('git', ['show', '9572b9ce:desktop/src/lib/rowRun.ts']));
const { rowRun, beingWorkedOn } = await import(pathToFileURL(baselinePath));
const { queueRowStates } = await import('../../desktop/src/lib/rowRun.ts');
const count = Number(process.argv[2] ?? 1000);
const jobs = Array.from({ length: count }, (_, index) => ({
  id: `j${index}`,
  media_id: `m${index}`,
  media_kind: 'image',
  status: index === 0 ? 'running' : index % 10 === 0 ? 'completed' : 'queued',
  progress: index === 0 ? 23 : 0,
  model_label: 'Quick',
  created_at: 1000000 + index,
  elapsed_seconds: 12,
}));
const activeId = 'j0';
const engineIds = ['j0'];
const failed = (jobList, id) => {
  let latest;
  for (const job of jobList) {
    if (job.media_id === id && (!latest || job.created_at > latest.created_at)) latest = job;
  }
  return latest?.status === 'failed' ? latest : undefined;
};
function baseline() {
  return jobs.map(({ media_id: id }) => ({
    run: rowRun(jobs, id, activeId),
    worked: beingWorkedOn(jobs, id, engineIds),
    failed: failed(jobs, id)?.id,
  }));
}
function changed() {
  const rows = queueRowStates(jobs, activeId, engineIds);
  return jobs.map(({ media_id: id }) => {
    const state = rows.get(id);
    return { run: state.run, worked: state.worked, failed: state.failed?.id };
  });
}
const samples = { baseline: [], changed: [] };
for (let i = 0; i < 5; i++) {
  let start = performance.now();
  const a = baseline();
  samples.baseline.push(performance.now() - start);
  start = performance.now();
  const b = changed();
  samples.changed.push(performance.now() - start);
  if (!isDeepStrictEqual(a, b)) throw new Error('row state mismatch');
}
const summary = Object.fromEntries(Object.entries(samples).map(([name, values]) => {
  const sorted = [...values].sort((a, b) => a - b);
  return [name, { median: sorted[2], min: sorted[0], max: sorted.at(-1), n: sorted.length }];
}));
console.log(JSON.stringify({ count, unit: 'ms', samples, summary }, null, 2));

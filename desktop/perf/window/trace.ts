import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { SourceMap } from 'node:module';
import { arch, hostname, platform } from 'node:os';
import { gzip } from 'node:zlib';
import { promisify } from 'node:util';
import type { CDPSession, Page, TestInfo } from '@playwright/test';

export type Workload = {
  action: () => Promise<void>;
  check?: () => Promise<void>;
  events?: string[];
  idle?: boolean;
};

type Frame = { functionName: string; url: string; lineNumber: number; columnNumber: number };
type ProfileNode = { id: number; callFrame: Frame };
type TraceEvent = {
  id?: string;
  name: string;
  cat: string;
  ph: string;
  pid: number;
  tid: number;
  ts: number;
  dur?: number;
  args?: {
    data?: {
      cpuProfile?: { nodes?: ProfileNode[]; samples?: number[] };
      timeDeltas?: number[];
      startTime?: number;
    };
  };
};

const compress = promisify(gzip);
const sum = (values: number[]) => values.reduce((total, value) => total + value, 0);

const fixtureSha256 = Promise.all(
  [
    './playwright.config.ts',
    './window.perf.ts',
    './trace.ts',
    '../../playwright.config.ts',
    '../../e2e/app.ts',
    '../../e2e/fake-host.ts',
    '../../e2e/fixtures.ts',
    '../../e2e/apx-fixture.ts',
  ].map((path) => readFile(new URL(path, import.meta.url))),
).then((files) => {
  const hash = createHash('sha256');
  for (const file of files) hash.update(file);
  return hash.digest('hex');
});

async function readTrace(cdp: CDPSession) {
  const complete = new Promise<string>((resolve, reject) =>
    cdp.once('Tracing.tracingComplete', ({ stream, dataLossOccurred }) => {
      if (!stream || dataLossOccurred) reject(new Error('Chromium trace incomplete'));
      else resolve(stream);
    }),
  );
  await cdp.send('Tracing.end');
  const handle = await complete;
  const parts: Buffer[] = [];
  try {
    for (;;) {
      const { data, base64Encoded, eof } = await cdp.send('IO.read', { handle, size: 1_048_576 });
      parts.push(Buffer.from(data, base64Encoded ? 'base64' : 'utf8'));
      if (eof) break;
    }
  } finally {
    await cdp.send('IO.close', { handle });
  }
  return Buffer.concat(parts);
}

async function sourceMap(url: string): Promise<SourceMap | undefined> {
  if (!/^http:\/\/localhost:\d+\//.test(url)) return;
  const response = await fetch(url);
  if (!response.ok) return;
  const script = await response.text();
  const directive = script.match(/^\/\/# sourceMappingURL=(\S+)$/m)?.[1];
  if (!directive) return;
  const inline = directive.match(/^data:application\/json[^,]*;base64,([\w+/=]+)$/);
  if (inline) return new SourceMap(JSON.parse(Buffer.from(inline[1], 'base64').toString()));
  const external = new URL(directive, url);
  if (external.origin !== new URL(url).origin) return;
  const map = await fetch(external);
  if (map.ok) return new SourceMap(await map.json());
}

const maps = new Map<string, Promise<SourceMap | undefined>>();

async function functionName(frame: Frame) {
  if (!frame.url) return frame.functionName || '(native/anonymous)';
  if (!maps.has(frame.url)) {
    // A missing map should leave a generated location in the trace summary.
    maps.set(
      frame.url,
      sourceMap(frame.url).catch(() => undefined),
    );
  }
  const entry = (await maps.get(frame.url))?.findEntry(frame.lineNumber, frame.columnNumber);
  const original = entry && 'originalSource' in entry ? entry : undefined;
  const url = new URL(original?.originalSource ?? frame.url, frame.url);
  const line = (original?.originalLine ?? frame.lineNumber) + 1;
  const path = decodeURIComponent(url.pathname).replace(/^.*\/(src|e2e)\//, '$1/');
  const loc = url.protocol === 'http:' || url.protocol === 'https:' ? path : url.href;
  return `${frame.functionName || '(anonymous)'} · ${loc}:${line}`;
}

async function summarizeTrace(trace: TraceEvent[], idle: boolean) {
  const marks = trace.filter(
    (event) => event.cat === 'blink.user_timing' && event.name.startsWith('localsr-perf:'),
  );
  const start = marks.find((event) => event.name === 'localsr-perf:start');
  const end = marks.find((event) => event.name === 'localsr-perf:end');
  if (!start || !end) throw new Error('Missing renderer trace marks');
  const main = trace.filter((event) => event.pid === start.pid && event.tid === start.tid);
  const timings = ['UpdateLayoutTree', 'Layout', 'Paint'];
  const renderingMs = Object.fromEntries(
    timings.map((name) => [
      name,
      sum(
        main
          .filter((event) => event.name === name && event.ts >= start.ts && event.ts < end.ts)
          .map(({ dur = 0 }) => dur / 1000),
      ),
    ]),
  );

  const frames = trace
    .filter(
      (event) =>
        event.pid === start.pid &&
        (event.name === 'DrawFrame' || (event.tid === start.tid && event.name === 'Paint')),
    )
    .sort((a, b) => a.ts - b.ts);
  const inputs = marks.filter((event) => event.name.startsWith('localsr-perf:input:'));
  const latency = inputs.map((event) => {
    const id = event.name.split(':').at(-1);
    const after = marks.find((mark) => mark.name === `localsr-perf:frame:${id}`);
    if (!after) throw new Error(`No rendering opportunity for input ${id}`);
    const paint = frames.find((frame) => frame.ts >= event.ts && frame.ts <= after.ts);
    return { ms: ((paint?.ts ?? after.ts) - event.ts) / 1000, traced: Boolean(paint) };
  });
  if (!idle && !latency.length) throw new Error('No measured inputs');

  const tasks = main.filter(
    (event) => event.cat === 'toplevel' && event.name.endsWith('RunTask') && event.ph === 'X',
  );
  if (!tasks.length) throw new Error('No renderer main-thread tasks in the Chromium trace');
  const taskMs = tasks.map(
    ({ ts, dur = 0 }) => Math.max(0, Math.min(end.ts, ts + dur) - Math.max(start.ts, ts)) / 1000,
  );
  const busyMs = sum(taskMs);
  const longTasksMs = taskMs.filter((duration) => duration > 50);

  const nodes = new Map<number, Frame>();
  const totals = new Map<number, number>();
  const profile = main.find((event) => event.name === 'Profile');
  let time = profile?.args?.data?.startTime;
  if (time === undefined) throw new Error('Chromium trace did not contain a renderer CPU profile');
  const chunks = trace.filter(
    (event) => event.pid === start.pid && event.id === profile?.id && event.name === 'ProfileChunk',
  );
  if (!chunks.length) throw new Error('No samples for the renderer CPU profile');
  for (const event of chunks) {
    const data = event.args?.data;
    for (const node of data?.cpuProfile?.nodes ?? []) nodes.set(node.id, node.callFrame);
    const deltas = data?.timeDeltas ?? [];
    for (const [index, id] of (data?.cpuProfile?.samples ?? []).entries()) {
      const duration = deltas[index];
      time += duration;
      if (time > start.ts && time < end.ts) totals.set(id, (totals.get(id) ?? 0) + duration / 1000);
    }
  }
  const sampled = await Promise.all(
    [...totals].map(async ([id, ms]) => ({
      name: await functionName(nodes.get(id)!),
      ms,
    })),
  );
  const selfTimeMs: Record<string, number> = {};
  for (const { name, ms } of sampled) selfTimeMs[name] = (selfTimeMs[name] ?? 0) + ms;

  const traceMs = (end.ts - start.ts) / 1000;
  return {
    latency,
    traceMs,
    busyMs,
    longTasksMs,
    selfTimeMs,
    rendererPid: start.pid,
    renderingMs,
  };
}

export async function measure(page: Page, info: TestInfo, workload: Workload) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await Promise.all([...document.images].map((image) => image.decode().catch(() => {})));
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
    );
  });
  const cdp = await page.context().newCDPSession(page);
  const browser = page.context().browser();
  const browserCdp = workload.idle ? await browser?.newBrowserCDPSession() : undefined;
  const processMetrics = () => browserCdp?.send('SystemInfo.getProcessInfo');
  await cdp.send('Performance.enable');
  const metrics = async () =>
    Object.fromEntries(
      (await cdp.send('Performance.getMetrics')).metrics.map(({ name, value }) => [name, value]),
    );

  await cdp.send('Tracing.start', {
    transferMode: 'ReturnAsStream',
    traceConfig: {
      includedCategories: [
        'blink.user_timing',
        'devtools.timeline',
        'toplevel',
        'cc',
        'benchmark',
        'disabled-by-default-v8.cpu_profiler',
        'disabled-by-default-v8.cpu_profiler.hires',
      ],
    },
  });
  const processBefore = await processMetrics();
  const before = await metrics();
  await page.evaluate((inputs) => {
    let number = 0;
    function markInput(event: Event) {
      const id = ++number;
      performance.mark(`localsr-perf:input:${id}`, { startTime: event.timeStamp });
      requestAnimationFrame(() =>
        setTimeout(() => performance.mark(`localsr-perf:frame:${id}`), 0),
      );
    }
    function finish() {
      for (const name of inputs) window.removeEventListener(name, markInput, true);
      performance.mark('localsr-perf:end');
    }
    Object.assign(window, { finishPerf: finish });
    for (const name of inputs)
      window.addEventListener(name, markInput, { capture: true, passive: true });
    performance.mark('localsr-perf:start');
  }, workload.events ?? []);

  let completed = false;
  try {
    await workload.action();
    await workload.check?.();
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() =>
            requestAnimationFrame(() => {
              (window as unknown as { finishPerf: () => void }).finishPerf();
              resolve();
            }),
          ),
        ),
    );
    completed = true;
  } finally {
    const after = await metrics();
    const processAfter = await processMetrics();
    const trace = await readTrace(cdp);
    await cdp.detach();
    await browserCdp?.detach();
    await writeFile(info.outputPath('chromium-trace.json.gz'), await compress(trace));
    if (completed) {
      const { traceEvents } = JSON.parse(trace.toString()) as { traceEvents: TraceEvent[] };
      const measured = await summarizeTrace(traceEvents, workload.idle ?? false);
      const cpuBefore = processBefore?.processInfo.find(
        ({ id }) => id === measured.rendererPid,
      )?.cpuTime;
      const cpuAfter = processAfter?.processInfo.find(
        ({ id }) => id === measured.rendererPid,
      )?.cpuTime;
      await page.mouse.move(0, 0);
      const png = await page.screenshot({
        path: info.outputPath('after.png'),
        animations: 'disabled',
        caret: 'hide',
      });
      await writeFile(
        info.outputPath('measurement.json'),
        JSON.stringify(
          {
            workload: info.title,
            repeat: info.repeatEachIndex + 1,
            browser: browser?.version(),
            machine: { hostname: hostname(), platform: platform(), arch: arch() },
            viewport: page.viewportSize(),
            fixtureSha256: await fixtureSha256,
            ...measured,
            heapBefore: before.JSHeapUsedSize,
            heapAfter: after.JSHeapUsedSize,
            rendererCpuMs:
              cpuBefore === undefined || cpuAfter === undefined
                ? undefined
                : (cpuAfter - cpuBefore) * 1000,
            pngSha256: createHash('sha256').update(png).digest('hex'),
          },
          null,
          2,
        ) + '\n',
      );
    }
  }
}

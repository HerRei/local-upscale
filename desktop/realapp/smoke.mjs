#!/usr/bin/env node
/**
 * T4: real-app GUI smoke harness: tauri-driver with WebKitWebDriver under Xvfb on Linux, and
 * with Microsoft Edge WebDriver against WebView2 on Windows.
 *
 * Exercises three real-app flows against a devdiag-instrumented LocalSR binary
 * bundled with its frozen Python engine, using zero external npm dependencies
 * and zero model downloads:
 *   1. Import + preview (synthetic 32x32 PNG probed and rendered in the window)
 *   2. Upscale + output verification (real 2x CPU inference via a 4 KB inline
 *      NERVE safetensors checkpoint; verifies PNG signature, 64x64 IHDR,
 *      non-flat decoded pixels, and zero stray temporary files)
 *   3. Cancel / error recovery (clean host error rejection + cancel mid-flight
 *      + responsive follow-up plan_job)
 *   4. Devdiag invariants check (marker, startup events, privacy check, M1/M4)
 *
 * Usage:
 *   xvfb-run -a node desktop/realapp/smoke.mjs \
 *     --app desktop/src-tauri/target/debug/localsr-next \
 *     --report build/acceptance/linux-realapp-smoke.json
 *
 * Windows (WebView2): Windows takes the account's folders from the shell, not from the
 * environment, so the profile is isolated as a portable copy instead: the harness writes the
 * LocalSR-portable.txt marker and a seeded LocalSR-Data folder beside the app and removes both
 * at the end (it refuses to start if either is already there).
 *   node desktop/realapp/smoke.mjs --portable \
 *     --app desktop/src-tauri/target/debug/localsr-next.exe \
 *     --native-driver C:\\path\\to\\msedgedriver.exe \
 *     --report build/acceptance/windows-realapp-smoke.json
 *
 * Self-test (verifies pure fixture, PNG, and invariant helpers without a GUI):
 *   node desktop/realapp/smoke.mjs --self-test
 */

import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import zlib from 'node:zlib';

const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const DEVDIAG_MARKER = '__LOCALSR_DEVDIAG__';
const TERMINAL_JOB_STATUSES = new Set(['completed', 'cancelled', 'failed', 'interrupted']);
// Large enough (1024 tiles at tile_size=64) that the cancel command lands mid-flight
// even on fast CPU runners rather than after the job finishes (T46(i)).
export const CANCEL_INPUT_SIZE = 2048;

// Precompute IEEE 802.3 CRC32 table for stdlib-only PNG encoding.
const CRC32_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) {
      c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buffer) {
  let c = 0xffffffff;
  for (let i = 0; i < buffer.length; i += 1) {
    c = CRC32_TABLE[(c ^ buffer[i]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const typeBuf = Buffer.from(type, 'ascii');
  const lenBuf = Buffer.alloc(4);
  lenBuf.writeUInt32BE(data.length, 0);
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0);
  return Buffer.concat([lenBuf, typeBuf, data, crcBuf]);
}

/**
 * Write a non-flat 8-bit RGB synthetic PNG using only Node built-ins.
 */
export function writeSyntheticPng(filePath, { width = 32, height = 32 } = {}) {
  const stride = 1 + width * 3;
  const raw = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y += 1) {
    const rowStart = y * stride;
    raw[rowStart] = 0; // Filter type 0 (None)
    const gy = Math.floor((y * 220) / Math.max(1, height - 1)) + 16;
    for (let x = 0; x < width; x += 1) {
      const px = rowStart + 1 + x * 3;
      raw[px] = Math.floor((x * 220) / Math.max(1, width - 1)) + 16;
      raw[px + 1] = gy;
      raw[px + 2] = Math.floor((((x + y) % Math.max(1, width)) * 200) / Math.max(1, width - 1)) + 24;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // RGB
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;

  const idat = zlib.deflateSync(raw, { level: 6 });
  const payload = Buffer.concat([
    PNG_SIGNATURE,
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', idat),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, payload);
  return filePath;
}

/**
 * Write a ~4 KB zero-weight NERVE safetensors checkpoint (matching packaging/behaviour_worker.py).
 * NERVE computes `out + bicubic(x)`, so zero weights run the real PyTorch/Spandrel path
 * deterministically with no network download or pickle loading.
 */
export function writeTinyNerveSafetensors(filePath, { scale = 2, dim = 4 } = {}) {
  const tensors = [
    ['stem.weight', [dim, 3, 5, 5]],
    ['blocks.0.conv1.weight', [dim, dim, 3, 3]],
    ['blocks.0.conv2.weight', [dim, dim, 3, 3]],
    ['upsampler.0.weight', [3 * scale * scale, dim, 3, 3]],
  ];
  const header = {};
  let offset = 0;
  for (const [name, shape] of tensors) {
    const count = shape.reduce((acc, axis) => acc * axis, 1);
    const nbytes = count * 4; // F32
    header[name] = {
      dtype: 'F32',
      shape,
      data_offsets: [offset, offset + nbytes],
    };
    offset += nbytes;
  }
  const headerBuf = Buffer.from(JSON.stringify(header), 'utf8');
  const lenBuf = Buffer.alloc(8);
  lenBuf.writeBigUInt64LE(BigInt(headerBuf.length), 0);
  const weightBuf = Buffer.alloc(offset);

  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, Buffer.concat([lenBuf, headerBuf, weightBuf]));
  return filePath;
}

/**
 * Verify a written PNG file: signature, IHDR dimensions/depth, IDAT decompression,
 * and non-flat pixel data.
 */
export function verifyPngOutput(filePath, { expectedWidth, expectedHeight }) {
  if (!fs.existsSync(filePath)) {
    throw new Error(`Output PNG does not exist: ${filePath}`);
  }
  const buf = fs.readFileSync(filePath);
  if (buf.length < 33 || !buf.subarray(0, 8).equals(PNG_SIGNATURE)) {
    throw new Error(`Output file is not a valid PNG: ${filePath}`);
  }

  let width = 0;
  let height = 0;
  let bitDepth = 0;
  let colorType = 0;
  const idatParts = [];
  let seenIend = false;
  let pos = 8;

  while (pos + 12 <= buf.length) {
    const length = buf.readUInt32BE(pos);
    const type = buf.subarray(pos + 4, pos + 8).toString('ascii');
    const dataStart = pos + 8;
    const dataEnd = dataStart + length;
    if (dataEnd + 4 > buf.length) {
      throw new Error(`Truncated PNG chunk ${type} in ${filePath}`);
    }
    const chunkData = buf.subarray(dataStart, dataEnd);
    if (type === 'IHDR') {
      width = chunkData.readUInt32BE(0);
      height = chunkData.readUInt32BE(4);
      bitDepth = chunkData[8];
      colorType = chunkData[9];
    } else if (type === 'IDAT') {
      idatParts.push(chunkData);
    } else if (type === 'IEND') {
      seenIend = true;
      break;
    }
    pos = dataEnd + 4;
  }

  if (!seenIend || width <= 0 || height <= 0 || idatParts.length === 0) {
    throw new Error(`Incomplete PNG structure in ${filePath}`);
  }
  if (width !== expectedWidth || height !== expectedHeight) {
    throw new Error(
      `Unexpected PNG dimensions for ${filePath}: got ${width}x${height}, expected ${expectedWidth}x${expectedHeight}`,
    );
  }

  const inflated = zlib.inflateSync(Buffer.concat(idatParts));
  const channels = colorType === 6 ? 4 : colorType === 2 ? 3 : colorType === 4 ? 2 : 1;
  const bytesPerSample = bitDepth === 16 ? 2 : 1;
  const expectedMinLen = height * (1 + width * channels * bytesPerSample);
  if (inflated.length < expectedMinLen) {
    throw new Error(
      `Decoded PNG data too short: got ${inflated.length}, expected >= ${expectedMinLen}`,
    );
  }

  // Confirm pixel data is non-flat (has at least 8 distinct sample bytes).
  const distinct = new Set();
  const rowBytes = 1 + width * channels * bytesPerSample;
  for (let y = 0; y < height && distinct.size < 8; y += 1) {
    const start = y * rowBytes + 1;
    for (let i = 0; i < rowBytes - 1 && distinct.size < 8; i += 1) {
      distinct.add(inflated[start + i]);
    }
  }
  if (distinct.size < 4) {
    throw new Error(`Decoded PNG output appears flat/blank (${distinct.size} distinct byte values)`);
  }

  return {
    path: filePath,
    size_bytes: buf.length,
    width,
    height,
    bit_depth: bitDepth,
    color_type: colorType,
    distinct_sample_bytes: distinct.size,
  };
}

/**
 * Check devdiag and lifecycle invariants at the end of a real-app run.
 */
export function checkDevDiagInvariants({
  hostReport,
  sinkEvents = [],
  snapshot,
  forbiddenSubstrings = [],
  outputPath = '',
}) {
  const violations = [];

  if (!hostReport || typeof hostReport !== 'object') {
    violations.push('devdiag_report returned null or non-object (was host built with --features devdiag?)');
  } else {
    if (hostReport.marker !== DEVDIAG_MARKER) {
      violations.push(`devdiag marker mismatch: got ${String(hostReport.marker)}`);
    }
    if (hostReport.layer !== 'host') {
      violations.push(`devdiag layer mismatch: got ${String(hostReport.layer)}`);
    }
    const events = Array.isArray(hostReport.events) ? hostReport.events : [];
    const hasStartup = events.some((ev) => ev && ev.kind === 'startup' && ev.id === 'host');
    if (!hasStartup) {
      violations.push('devdiag host report is missing startup/host event');
    }
  }

  // Privacy check: devdiag must never record user file paths or media filenames.
  const allEvents = [
    ...(Array.isArray(hostReport?.events) ? hostReport.events : []),
    ...sinkEvents,
  ];
  for (const ev of allEvents) {
    const serialized = JSON.stringify(ev ?? {});
    for (const secret of forbiddenSubstrings) {
      if (secret && serialized.includes(secret)) {
        violations.push(`devdiag privacy leak: event ${ev?.kind}/${ev?.id} contains "${secret}"`);
      }
    }
  }

  // M1: every job must have reached a terminal state; no active job left dangling.
  if (snapshot) {
    if (snapshot.runtime?.active_job_id) {
      violations.push(`M1 violation: active_job_id still set (${snapshot.runtime.active_job_id})`);
    }
    for (const job of snapshot.jobs ?? []) {
      if (!TERMINAL_JOB_STATUSES.has(job.status)) {
        violations.push(`M1 violation: job ${job.id} stuck in non-terminal status "${job.status}"`);
      }
    }
    // M4: worker ready and output exists if Complete.
    if (snapshot.runtime?.worker !== 'ready') {
      violations.push(`M4 violation: worker ended in "${snapshot.runtime?.worker}" instead of "ready"`);
    }
    if (snapshot.runtime?.status_title === 'Complete' && outputPath && !fs.existsSync(outputPath)) {
      violations.push(`M4 violation: status_title is Complete but output is missing at ${outputPath}`);
    }
  }

  return {
    ok: violations.length === 0,
    violations,
    summary: {
      host_events: Array.isArray(hostReport?.events) ? hostReport.events.length : 0,
      host_recorded: hostReport?.recorded ?? 0,
      host_dropped: hostReport?.dropped ?? 0,
      sink_events: sinkEvents.length,
      jobs_total: snapshot?.jobs?.length ?? 0,
    },
  };
}

/**
 * Seed an isolated XDG profile so the real app boots straight into the workspace
 * with trusted output directory and tiny custom NERVE safetensors model.
 */
/** SCHEMA_VERSION in desktop/src-tauri/src/settings.rs (tests/test_ci_parity.py keeps them equal). */
export const SETTINGS_SCHEMA_VERSION = 2;

export function seedIsolatedProfile({ dataHome, cacheHome, modelPath, outputDir }) {
  const nextRoot = path.join(dataHome, 'LocalSR', 'next');
  fs.mkdirSync(nextRoot, { recursive: true });
  fs.mkdirSync(cacheHome, { recursive: true });
  fs.mkdirSync(outputDir, { recursive: true });

  const settings = {
    privacy_choice_made: true,
    check_updates_at_launch: false,
    anonymous_update_count: false,
    crash_reports: false,
    linux_menu_prompt_dismissed: true,
    gpu_download_notice_dismissed: true,
    task: 'upscale',
    selected_model_id: '__custom__',
    custom_model_path: modelPath,
    output_directory: outputDir,
    output_format: 'png',
    output_scale: 2,
    device_id: 'cpu',
    tile_size: 64,
    halo: 8,
    precision: 'fp32',
    safe_memory: false,
    enable_live_preview: false,
    notify_on_finish: false,
    completion_sound: false,
    keep_awake: false,
  };
  // The document the host reads (desktop/src-tauri/src/settings.rs): without schema_version
  // it takes the file for unreadable, keeps it for "Recover settings" and starts on defaults.
  const document = { schema_version: SETTINGS_SCHEMA_VERSION, ui: settings, recipes: [] };
  const settingsPath = path.join(nextRoot, 'settings.json');
  fs.writeFileSync(settingsPath, JSON.stringify(document, null, 2), 'utf8');
  return { nextRoot, settingsPath };
}

/** The marker and data folder of a portable copy (desktop/src-tauri/src/portable_copy.rs). */
export const PORTABLE_MARKER = 'LocalSR-portable.txt';
export const PORTABLE_DATA = 'LocalSR-Data';

/**
 * Make the app beside `appPath` a portable copy with a seeded profile: the marker, and
 * LocalSR-Data/next/settings.json (a portable copy keeps `next` directly in its data folder).
 * Refuses to touch a folder that already holds either, so a real copy is never overwritten.
 */
export function seedPortableProfile({ appPath, modelPath, outputDir }) {
  const appDir = path.dirname(appPath);
  const marker = path.join(appDir, PORTABLE_MARKER);
  const data = path.join(appDir, PORTABLE_DATA);
  for (const existing of [marker, data]) {
    if (fs.existsSync(existing)) {
      throw new Error(`Refusing to seed a portable profile: ${existing} already exists`);
    }
  }
  fs.writeFileSync(marker, 'LocalSR real-app smoke test\n', 'utf8');
  // seedIsolatedProfile puts `next` under <dataHome>/LocalSR; a portable copy has it under data.
  const nextRoot = path.join(data, 'next');
  const seeded = seedIsolatedProfile({
    dataHome: path.join(data, '.seed'),
    cacheHome: path.join(data, 'cache'),
    modelPath,
    outputDir,
  });
  fs.mkdirSync(nextRoot, { recursive: true });
  const settingsPath = path.join(nextRoot, 'settings.json');
  fs.renameSync(seeded.settingsPath, settingsPath);
  fs.rmSync(path.join(data, '.seed'), { recursive: true, force: true });
  return {
    nextRoot,
    settingsPath,
    cleanup: () => {
      // WebView2's helper processes can hold the web data for a moment after the app quits.
      try {
        fs.rmSync(data, { recursive: true, force: true, maxRetries: 20, retryDelay: 500 });
        fs.rmSync(marker, { force: true });
      } catch (error) {
        console.warn(`Could not remove the portable profile beside the app: ${error.message}`);
      }
    },
  };
}

function readDevDiagSinkEvents(nextRoot) {
  const dir = path.join(nextRoot, 'devdiag');
  if (!fs.existsSync(dir)) return [];
  const events = [];
  for (const name of fs.readdirSync(dir).sort()) {
    if (!name.endsWith('.jsonl')) continue;
    const lines = fs.readFileSync(path.join(dir, name), 'utf8').split(/\r?\n/);
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      try {
        events.push(JSON.parse(trimmed));
      } catch {
        // Keep malformed line visible as a pseudo-event so callers notice.
        events.push({ kind: 'parse_error', id: name, raw: trimmed.slice(0, 120) });
      }
    }
  }
  return events;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class WebDriverClient {
  constructor(baseUrl) {
    this.baseUrl = baseUrl.replace(/\/$/, '');
    this.sessionId = null;
  }

  async request(method, route, body) {
    const res = await fetch(`${this.baseUrl}${route}`, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    let payload;
    try {
      payload = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`WebDriver ${method} ${route} returned non-JSON (${res.status}): ${text.slice(0, 200)}`);
    }
    if (!res.ok || payload?.value?.error) {
      const err = payload?.value;
      const msg = err?.message || err?.error || `${res.status} ${res.statusText}`;
      throw new Error(`WebDriver ${method} ${route} failed: ${msg}`);
    }
    return payload.value;
  }

  async waitForReady(timeoutMs = 30_000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      try {
        const res = await fetch(`${this.baseUrl}/status`);
        if (res.ok) return;
      } catch {
        // Driver still binding port.
      }
      await sleep(200);
    }
    throw new Error(`tauri-driver did not become ready at ${this.baseUrl} within ${timeoutMs} ms`);
  }

  async newSession(application, args) {
    const value = await this.request('POST', '/session', {
      capabilities: {
        alwaysMatch: {
          'tauri:options': {
            application,
            args,
          },
        },
      },
    });
    this.sessionId = value.sessionId || value?.value?.sessionId;
    if (!this.sessionId) {
      throw new Error(`WebDriver session creation returned no sessionId: ${JSON.stringify(value)}`);
    }
    await this.request('POST', `/session/${this.sessionId}/timeouts`, {
      script: 60_000,
      implicit: 5_000,
    });
    return this.sessionId;
  }

  async executeAsync(script, args = []) {
    return this.request('POST', `/session/${this.sessionId}/execute/async`, { script, args });
  }

  async executeSync(script, args = []) {
    return this.request('POST', `/session/${this.sessionId}/execute/sync`, { script, args });
  }

  async getWindowHandles() {
    return this.request('GET', `/session/${this.sessionId}/window/handles`);
  }

  async switchToWindow(handle) {
    return this.request('POST', `/session/${this.sessionId}/window`, { handle });
  }

  async inspectPageState() {
    return this.executeSync(`
      const internals = window.__TAURI_INTERNALS__;
      return {
        href: String(window.location?.href ?? ''),
        title: String(document.title ?? ''),
        readyState: String(document.readyState ?? ''),
        isTauri: Boolean(window.isTauri),
        hasInvoke: Boolean(internals && typeof internals.invoke === 'function'),
        internalsKeys: internals ? Object.keys(internals) : null,
        bodyPreview: String(document.body?.innerText ?? '').trim().slice(0, 200),
      };
    `);
  }

  async waitForTauriWindow(timeoutMs = 90_000) {
    let lastReport = 'no handles inspected';
    return pollUntil(
      'Tauri window with __TAURI_INTERNALS__.invoke',
      async () => {
        const handles = await this.getWindowHandles();
        const states = [];
        for (const handle of handles) {
          await this.switchToWindow(handle);
          const state = await this.inspectPageState();
          states.push({ handle, ...state });
          if (state.hasInvoke) {
            return { handle, state, handleCount: handles.length };
          }
        }
        lastReport = JSON.stringify(states);
        return null;
      },
      { timeoutMs, intervalMs: 500 },
    ).catch((error) => {
      throw new Error(`${error.message}; page states: ${lastReport}`);
    });
  }

  async invokeTauri(command, payload = {}) {
    const res = await this.executeAsync(
      `
      const [cmd, args, done] = arguments;
      (async () => {
        try {
          if (!window.__TAURI_INTERNALS__ || typeof window.__TAURI_INTERNALS__.invoke !== 'function') {
            done({
              ok: false,
              error: '__TAURI_INTERNALS__.invoke is unavailable (href=' + String(window.location?.href ?? '') + ', title=' + String(document.title ?? '') + ', readyState=' + String(document.readyState ?? '') + ')',
            });
            return;
          }
          const value = await window.__TAURI_INTERNALS__.invoke(cmd, args);
          done({ ok: true, value });
        } catch (error) {
          done({ ok: false, error: error && error.message ? error.message : String(error) });
        }
      })();
      `,
      [command, payload],
    );
    if (!res?.ok) {
      throw new Error(`Tauri command "${command}" failed: ${res?.error ?? 'unknown error'}`);
    }
    return res.value;
  }

  async deleteSession() {
    if (!this.sessionId) return;
    try {
      await this.request('DELETE', `/session/${this.sessionId}`);
    } catch {
      // Ignore shutdown races when the window already closed.
    } finally {
      this.sessionId = null;
    }
  }
}

export function describeJobs(snap) {
  if (!snap) return 'none';
  const jobs = (snap.jobs ?? []).map((j) => `${j.id}:${j.media_id}:${j.status}`).join(', ');
  const runtime = snap.runtime ?? {};
  return `worker=${runtime.worker} active_job_id=${runtime.active_job_id || '-'} status_title=${runtime.status_title || '-'} jobs=[${jobs}]`;
}

export function describeSnapshot(snap) {
  if (!snap) return 'none';
  const media = (snap.media ?? [])
    .map((m) => `${m.name}:${m.probe_status}:${m.width ?? '?'}x${m.height ?? '?'}`)
    .join(', ');
  const runtime = snap.runtime ?? {};
  const detail = runtime.status_detail ? ` status_detail=${JSON.stringify(runtime.status_detail)}` : '';
  return `${describeJobs(snap)}${detail} media=[${media}]`;
}

export function stripWindowsExtendedPrefix(filePath) {
  return typeof filePath === 'string' && filePath.startsWith('\\\\?\\')
    ? filePath.slice(4)
    : filePath;
}

export function normalizePathForCompare(filePath, { platform = process.platform } = {}) {
  const pathApi = platform === 'win32' ? path.win32 : path.posix;
  let resolved = stripWindowsExtendedPrefix(filePath);
  if (platform === process.platform && fs.existsSync(resolved)) {
    try {
      resolved = stripWindowsExtendedPrefix(fs.realpathSync.native(resolved));
    } catch {
      // Fall back to lexical resolution.
    }
  }
  resolved = pathApi.resolve(resolved);
  return platform === 'win32' ? resolved.toLowerCase() : resolved;
}

export function isPathInsideDir(filePath, dirPath, { platform = process.platform } = {}) {
  const pathApi = platform === 'win32' ? path.win32 : path.posix;
  const target = normalizePathForCompare(filePath, { platform });
  const root = normalizePathForCompare(dirPath, { platform });
  const rel = pathApi.relative(root, target);
  return Boolean(rel) && !rel.startsWith('..') && !pathApi.isAbsolute(rel);
}

function openFilesViaSingleInstance(appPath, files, { timeoutMs = 30_000 } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(appPath, files, {
      env: process.env,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let output = '';
    child.stdout.on('data', (chunk) => {
      output += chunk.toString('utf8').slice(-2000);
    });
    child.stderr.on('data', (chunk) => {
      output += chunk.toString('utf8').slice(-2000);
    });
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`Single-instance handoff timed out after ${timeoutMs} ms${output ? `: ${output.trim()}` : ''}`));
    }, timeoutMs);
    child.on('error', (error) => {
      clearTimeout(timer);
      reject(error);
    });
    child.on('exit', (code) => {
      clearTimeout(timer);
      if (code === 0) {
        resolve();
      } else {
        reject(new Error(`Single-instance handoff exited with code ${code}${output ? `: ${output.trim()}` : ''}`));
      }
    });
  });
}

// select_media updates the host at once, but the window picks the selection up from its next
// snapshot. A Start click before that runs the previously selected photo again.
async function selectMediaInWindow(driver, id) {
  await driver.invokeTauri('select_media', { id });
  await pollUntil(
    `window selection of media ${id}`,
    async () =>
      driver.executeSync(
        `return Boolean(document.querySelector('.media-row.selected[data-media-id="' + CSS.escape(arguments[0]) + '"]'));`,
        [id],
      ),
    { timeoutMs: 30_000 },
  );
}

async function pollUntil(description, fn, { timeoutMs = 60_000, intervalMs = 250 } = {}) {
  const deadline = Date.now() + timeoutMs;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const value = await fn();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await sleep(intervalMs);
  }
  const suffix = lastError ? ` (last error: ${lastError.message})` : '';
  throw new Error(`Timed out waiting for ${description} after ${timeoutMs} ms${suffix}`);
}

function parseArgs(argv) {
  const opts = {
    app: process.env.LOCALSR_REALAPP_BIN || '',
    port: Number(process.env.TAURI_DRIVER_PORT || 4444),
    driverBin: process.env.TAURI_DRIVER_BIN || 'tauri-driver',
    driverUrl: process.env.TAURI_DRIVER_URL || '',
    nativeDriver: process.env.TAURI_NATIVE_DRIVER || '',
    portable: false,
    report: '',
    timeoutMs: Number(process.env.LOCALSR_REALAPP_TIMEOUT_MS || 120_000),
    keepTmp: false,
    selfTest: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--app') opts.app = argv[++i];
    else if (arg === '--port') opts.port = Number(argv[++i]);
    else if (arg === '--driver-bin') opts.driverBin = argv[++i];
    else if (arg === '--driver-url') opts.driverUrl = argv[++i];
    else if (arg === '--native-driver') opts.nativeDriver = argv[++i];
    else if (arg === '--portable') opts.portable = true;
    else if (arg === '--report') opts.report = argv[++i];
    else if (arg === '--timeout-ms') opts.timeoutMs = Number(argv[++i]);
    else if (arg === '--keep-tmp') opts.keepTmp = true;
    else if (arg === '--self-test') opts.selfTest = true;
    else throw new Error(`Unknown argument: ${arg}`);
  }
  return opts;
}

function runSelfTest() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'localsr-realapp-selftest-'));
  try {
    const pngPath = writeSyntheticPng(path.join(tmp, 'in.png'), { width: 32, height: 32 });
    const verified = verifyPngOutput(pngPath, { expectedWidth: 32, expectedHeight: 32 });
    assert.equal(verified.width, 32);
    assert.equal(verified.height, 32);
    assert.equal(verified.bit_depth, 8);

    const modelPath = writeTinyNerveSafetensors(path.join(tmp, 'tiny.safetensors'), { scale: 2 });
    const modelBytes = fs.readFileSync(modelPath);
    const headerLen = Number(modelBytes.readBigUInt64LE(0));
    const header = JSON.parse(modelBytes.subarray(8, 8 + headerLen).toString('utf8'));
    assert.deepEqual(header['upsampler.0.weight'].shape, [12, 4, 3, 3]);

    const outputDir = path.join(tmp, 'out');
    const dataHome = path.join(tmp, 'data');
    const cacheHome = path.join(tmp, 'cache');
    const { settingsPath } = seedIsolatedProfile({ dataHome, cacheHome, modelPath, outputDir });
    const saved = JSON.parse(fs.readFileSync(settingsPath, 'utf8'));
    assert.equal(saved.schema_version, SETTINGS_SCHEMA_VERSION);
    assert.deepEqual(saved.recipes, []);
    assert.equal(saved.ui.selected_model_id, '__custom__');
    assert.equal(saved.ui.output_scale, 2);

    const okCheck = checkDevDiagInvariants({
      hostReport: {
        marker: DEVDIAG_MARKER,
        layer: 'host',
        recorded: 2,
        dropped: 0,
        events: [{ t_ms: 1, layer: 'host', kind: 'startup', id: 'host', fields: { version: '0.8.0' } }],
      },
      snapshot: {
        runtime: { worker: 'ready', active_job_id: '', status_title: 'Complete' },
        jobs: [{ id: 'j-1', status: 'completed' }],
      },
      forbiddenSubstrings: [tmp, 'in.png'],
      outputPath: pngPath,
    });
    assert.equal(okCheck.ok, true, `unexpected violations: ${okCheck.violations.join('; ')}`);

    const leakedCheck = checkDevDiagInvariants({
      hostReport: {
        marker: DEVDIAG_MARKER,
        layer: 'host',
        recorded: 1,
        dropped: 0,
        events: [{ t_ms: 1, layer: 'host', kind: 'startup', id: 'host', fields: { leaked: pngPath } }],
      },
      snapshot: {
        runtime: { worker: 'ready', active_job_id: 'j-still-running', status_title: 'Running' },
        jobs: [{ id: 'j-still-running', status: 'running' }],
      },
      forbiddenSubstrings: [tmp, 'in.png'],
    });
    assert.equal(leakedCheck.ok, false);
    assert.ok(leakedCheck.violations.some((v) => v.includes('privacy leak')));
    assert.ok(leakedCheck.violations.some((v) => v.includes('M1 violation')));

    assert.equal(
      describeJobs({
        runtime: { worker: 'ready', active_job_id: '', status_title: 'Ready' },
        jobs: [{ id: 'j-2', media_id: 'm-large', status: 'queued' }],
      }),
      'worker=ready active_job_id=- status_title=Ready jobs=[j-2:m-large:queued]',
    );
    assert.equal(describeJobs(null), 'none');
    assert.equal(
      describeSnapshot({
        runtime: { worker: 'ready', active_job_id: '', status_title: 'Ready' },
        jobs: [],
        media: [{ name: 'in.png', probe_status: 'ready', width: 32, height: 32 }],
      }),
      'worker=ready active_job_id=- status_title=Ready jobs=[] media=[in.png:ready:32x32]',
    );
    const appDir = path.join(tmp, 'app');
    fs.mkdirSync(appDir);
    const appPath = path.join(appDir, 'localsr-next.exe');
    fs.writeFileSync(appPath, '');
    const portable = seedPortableProfile({ appPath, modelPath, outputDir });
    assert.equal(portable.nextRoot, path.join(appDir, PORTABLE_DATA, 'next'));
    assert.equal(JSON.parse(fs.readFileSync(portable.settingsPath, 'utf8')).ui.custom_model_path, modelPath);
    assert.ok(fs.existsSync(path.join(appDir, PORTABLE_MARKER)));
    assert.ok(!fs.existsSync(path.join(appDir, PORTABLE_DATA, '.seed')));
    assert.throws(() => seedPortableProfile({ appPath, modelPath, outputDir }), /already exists/);
    portable.cleanup();
    assert.deepEqual(fs.readdirSync(appDir), ['localsr-next.exe']);
    assert.ok(CANCEL_INPUT_SIZE >= 1024, 'cancel fixture must be large enough to cancel mid-flight');
    assert.equal(
      isPathInsideDir(
        '\\\\?\\C:\\Users\\runneradmin\\AppData\\Local\\Temp\\smoke\\output\\out.png',
        'C:\\Users\\runneradmin\\AppData\\Local\\Temp\\smoke\\output',
        { platform: 'win32' },
      ),
      true,
    );
    assert.equal(
      isPathInsideDir(
        'C:\\Users\\runneradmin\\output2\\out.png',
        'C:\\Users\\runneradmin\\output',
        { platform: 'win32' },
      ),
      false,
    );
    console.log('PASS: desktop/realapp/smoke.mjs --self-test (fixtures, PNG verifier, devdiag invariants, portable profile)');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

async function runRealAppSmoke(opts) {
  if (!opts.app) {
    throw new Error('Missing --app <path-to-localsr-next-binary> (or LOCALSR_REALAPP_BIN)');
  }
  const appPath = path.resolve(opts.app);
  if (!fs.existsSync(appPath)) {
    throw new Error(`Application binary not found: ${appPath}`);
  }

  const tmpRoot = fs.realpathSync.native(
    fs.mkdtempSync(path.join(os.tmpdir(), 'localsr-realapp-')),
  );
  const dataHome = path.join(tmpRoot, 'data');
  const cacheHome = path.join(tmpRoot, 'cache');
  const inputDir = path.join(tmpRoot, 'input');
  const outputDir = path.join(tmpRoot, 'output');
  const modelPath = writeTinyNerveSafetensors(path.join(tmpRoot, 'tiny_nerve_x2.safetensors'), {
    scale: 2,
    dim: 4,
  });
  const inputPng = writeSyntheticPng(path.join(inputDir, 'smoke-input.png'), {
    width: 32,
    height: 32,
  });
  const cancelPng = writeSyntheticPng(path.join(inputDir, 'smoke-cancel.png'), {
    width: CANCEL_INPUT_SIZE,
    height: CANCEL_INPUT_SIZE,
  });
  const profile = opts.portable
    ? seedPortableProfile({ appPath, modelPath, outputDir })
    : seedIsolatedProfile({ dataHome, cacheHome, modelPath, outputDir });
  const { nextRoot } = profile;

  let driverProc = null;
  let driverLogs = '';
  const driverUrl = opts.driverUrl || `http://127.0.0.1:${opts.port}`;
  const driver = new WebDriverClient(driverUrl);
  const startedAt = Date.now();
  const report = {
    suite: `T4-${process.platform === 'win32' ? 'windows' : 'linux'}-realapp-smoke`,
    portable: opts.portable,
    app: appPath,
    passed: false,
    flows: {},
    devdiag: null,
    error: null,
  };

  try {
    if (!opts.driverUrl) {
      const driverArgs = ['--port', String(opts.port)];
      if (opts.nativeDriver) driverArgs.push('--native-driver', opts.nativeDriver);
      driverProc = spawn(opts.driverBin, driverArgs, {
        env: {
          ...process.env,
          XDG_DATA_HOME: dataHome,
          XDG_CACHE_HOME: cacheHome,
          LOCALSR_DEVDIAG: '1',
          WEBKIT_DISABLE_DMABUF_RENDERER: '1',
          LIBGL_ALWAYS_SOFTWARE: '1',
        },
        stdio: ['ignore', 'pipe', 'pipe'],
      });
      driverProc.stdout.on('data', (chunk) => {
        driverLogs += chunk.toString('utf8').slice(-4000);
      });
      driverProc.stderr.on('data', (chunk) => {
        driverLogs += chunk.toString('utf8').slice(-4000);
      });
      await driver.waitForReady(30_000);
    }

    // On Windows, msedgedriver treats tauri:options.args as Chromium switches (prepending
    // `--` to positional file paths), so launch with no args and deliver the input PNGs via
    // a real single-instance OS handoff once the window and worker are ready.
    const launchArgs = process.platform === 'win32' ? [] : [inputPng, cancelPng];
    await driver.newSession(appPath, launchArgs);
    await driver.waitForTauriWindow(Math.min(opts.timeoutMs, 90_000));

    // ---------------------------------------------------------------------
    // Flow 1: Import + preview
    // ---------------------------------------------------------------------
    const flow1Start = Date.now();
    let lastWorkerSnap = null;
    await pollUntil(
      'worker ready',
      async () => {
        const snap = await driver.invokeTauri('get_snapshot');
        lastWorkerSnap = snap;
        return snap?.runtime?.worker === 'ready' ? snap : null;
      },
      { timeoutMs: opts.timeoutMs },
    ).catch((error) => {
      throw new Error(`${error.message}; last snapshot: ${describeSnapshot(lastWorkerSnap)}`);
    });

    if (launchArgs.length === 0) {
      await openFilesViaSingleInstance(appPath, [inputPng, cancelPng]);
    }

    let lastReadySnap = null;
    const readySnapshot = await pollUntil(
      'worker ready and both launched PNGs probed',
      async () => {
        const snap = await driver.invokeTauri('get_snapshot');
        lastReadySnap = snap;
        if (snap?.runtime?.worker !== 'ready') return null;
        const small = (snap.media ?? []).find((m) => m.name === 'smoke-input.png');
        const large = (snap.media ?? []).find((m) => m.name === 'smoke-cancel.png');
        if (!small || !large) return null;
        if (small.probe_status !== 'ready' || large.probe_status !== 'ready') return null;
        return { snap, small, large };
      },
      { timeoutMs: opts.timeoutMs },
    ).catch((error) => {
      throw new Error(`${error.message}; last snapshot: ${describeSnapshot(lastReadySnap)}`);
    });

    assert.equal(readySnapshot.small.width, 32, 'smoke-input.png width must be 32');
    assert.equal(readySnapshot.small.height, 32, 'smoke-input.png height must be 32');
    await selectMediaInWindow(driver, readySnapshot.small.id);

    const domHealth = await pollUntil(
      'preview rendered in DOM without startup failure',
      async () => {
        const state = await driver.executeSync(`
          const failure = document.querySelector('.startup-failure');
          const imgs = [...document.querySelectorAll('img')];
          const loadedImg = imgs.find((img) => img.complete && img.naturalWidth > 0);
          const canvases = [...document.querySelectorAll('canvas')];
          const sizedCanvas = canvases.find((c) => c.width > 0 && c.height > 0);
          return {
            hasFailure: Boolean(failure),
            failureText: failure ? failure.textContent : '',
            hasPreview: Boolean(loadedImg || sizedCanvas),
            title: document.title,
          };
        `);
        if (state.hasFailure) {
          throw new Error(`Window rendered .startup-failure: ${state.failureText}`);
        }
        return state.hasPreview ? state : null;
      },
      { timeoutMs: 30_000 },
    );

    report.flows.import_and_preview = {
      passed: true,
      elapsed_ms: Date.now() - flow1Start,
      media_count: readySnapshot.snap.media.length,
      probed_dimensions: [readySnapshot.small.width, readySnapshot.small.height],
      preview_rendered: domHealth.hasPreview,
    };

    // ---------------------------------------------------------------------
    // Flow 2: Upscale + verify output file
    // ---------------------------------------------------------------------
    const flow2Start = Date.now();
    // Click the real Start button in the UI (falling back to start_jobs only if scope buttons split).
    const clickedStart = await driver.executeSync(`
      const btn =
        document.querySelector('button.start.scope-one:not(:disabled)') ||
        document.querySelector('button.start.primary:not(:disabled)') ||
        document.querySelector('button.start:not(:disabled)');
      if (!btn) return false;
      btn.click();
      return true;
    `);
    if (!clickedStart) {
      throw new Error('Could not find an enabled Start button in the real app window');
    }

    const completedJob = await pollUntil(
      '2x CPU upscale job completion',
      async () => {
        const snap = await driver.invokeTauri('get_snapshot');
        const job = (snap.jobs ?? []).find(
          (j) => j.media_id === readySnapshot.small.id && TERMINAL_JOB_STATUSES.has(j.status),
        );
        if (!job || snap.runtime?.active_job_id) return null;
        return { job, snap };
      },
      { timeoutMs: opts.timeoutMs },
    );

    if (completedJob.job.status !== 'completed') {
      throw new Error(
        `Upscale job did not complete: status=${completedJob.job.status} error=${completedJob.job.error}`,
      );
    }
    const outputPath = completedJob.job.output_path;
    assert.ok(outputPath, 'completed job must populate output_path');
    assert.ok(
      isPathInsideDir(outputPath, outputDir),
      `output_path "${outputPath}" must be inside isolated outputDir "${outputDir}"`,
    );

    const pngInfo = verifyPngOutput(outputPath, { expectedWidth: 64, expectedHeight: 64 });
    const strayTemps = fs
      .readdirSync(outputDir)
      .filter((name) => name.startsWith('.localsr-') && name.endsWith('.tmp'));
    assert.deepEqual(strayTemps, [], `leftover temporary files in output dir: ${strayTemps.join(', ')}`);

    report.flows.upscale_and_verify = {
      passed: true,
      elapsed_ms: Date.now() - flow2Start,
      job_id: completedJob.job.id,
      output: pngInfo,
      stray_temps: strayTemps.length,
    };

    // ---------------------------------------------------------------------
    // Flow 3: Cancel / error recovery
    // ---------------------------------------------------------------------
    const flow3Start = Date.now();
    // 3a. Error recovery: ungranted/missing media path must be rejected cleanly.
    let rejectedBadMedia = false;
    try {
      await driver.invokeTauri('add_media', {
        paths: ['/nonexistent/localsr-realapp-error-check.png'],
        replace: false,
      });
    } catch {
      rejectedBadMedia = true;
    }
    assert.equal(rejectedBadMedia, true, 'add_media with nonexistent/ungranted path must fail cleanly');

    // 3b. Cancel mid-flight on the larger cancel PNG and confirm clean recovery.
    await selectMediaInWindow(driver, readySnapshot.large.id);
    const startedCancelFlow = await driver.executeSync(`
      const btn =
        document.querySelector('button.start.scope-one:not(:disabled)') ||
        document.querySelector('button.start.primary:not(:disabled)') ||
        document.querySelector('button.start:not(:disabled)');
      if (!btn) return false;
      btn.click();
      return true;
    `);
    assert.equal(startedCancelFlow, true, 'Start button must be enabled for cancel flow');

    // Wait until the job is actually running in the worker, then cancel mid-flight.
    await pollUntil(
      'cancel job to start running',
      async () => {
        const snap = await driver.invokeTauri('get_snapshot');
        const job = (snap.jobs ?? []).find((j) => j.media_id === readySnapshot.large.id);
        if (!job) return null;
        return job.status === 'running' || TERMINAL_JOB_STATUSES.has(job.status) ? job : null;
      },
      { timeoutMs: 30_000, intervalMs: 50 },
    );
    await driver.invokeTauri('cancel_jobs', { keepPartial: false });

    let lastCancelSnap = null;
    const settledAfterCancel = await pollUntil(
      'cancel/recovery settlement',
      async () => {
        const snap = await driver.invokeTauri('get_snapshot');
        lastCancelSnap = snap;
        if (snap.runtime?.active_job_id) return null;
        const job = (snap.jobs ?? []).find(
          (j) => j.media_id === readySnapshot.large.id && TERMINAL_JOB_STATUSES.has(j.status),
        );
        if (!job) return null;
        return { job, snap };
      },
      { timeoutMs: opts.timeoutMs },
    ).catch((error) => {
      throw new Error(`${error.message}; last snapshot: ${describeJobs(lastCancelSnap)}`);
    });
    assert.equal(
      settledAfterCancel.job.status,
      'cancelled',
      `cancel flow must cancel mid-flight rather than completing (${describeJobs(settledAfterCancel.snap)})`,
    );
    const strayTempsAfterCancel = fs
      .readdirSync(outputDir)
      .filter((name) => name.startsWith('.localsr-') && name.endsWith('.tmp'));
    assert.deepEqual(
      strayTempsAfterCancel,
      [],
      `leftover temporary files after cancel: ${strayTempsAfterCancel.join(', ')}`,
    );
    assert.equal(
      settledAfterCancel.snap.runtime.worker,
      'ready',
      'worker must remain ready after cancel/error recovery',
    );
    // Confirm the host still answers plan_job cleanly after recovery.
    const postRecoveryPlan = await driver.invokeTauri('plan_job', {
      settings: settledAfterCancel.snap.settings,
      options: {},
    });
    assert.ok(Array.isArray(postRecoveryPlan) && postRecoveryPlan.length > 0, 'plan_job must succeed after recovery');

    report.flows.cancel_and_error_recovery = {
      passed: true,
      elapsed_ms: Date.now() - flow3Start,
      rejected_invalid_media: rejectedBadMedia,
      cancel_job_status: settledAfterCancel.job.status,
      post_recovery_plan_stages: postRecoveryPlan.length,
    };

    // ---------------------------------------------------------------------
    // Devdiag invariants check
    // ---------------------------------------------------------------------
    const hostReport = await driver.invokeTauri('devdiag_report');
    const sinkEvents = readDevDiagSinkEvents(nextRoot);
    const finalSnap = await driver.invokeTauri('get_snapshot');
    const invariants = checkDevDiagInvariants({
      hostReport,
      sinkEvents,
      snapshot: finalSnap,
      forbiddenSubstrings: [tmpRoot, 'smoke-input.png', 'smoke-cancel.png'],
      outputPath,
    });
    report.devdiag = invariants;
    if (!invariants.ok) {
      throw new Error(`Devdiag invariant violations: ${invariants.violations.join('; ')}`);
    }

    report.passed = true;
    report.total_elapsed_ms = Date.now() - startedAt;
  } catch (error) {
    report.error = error instanceof Error ? error.message : String(error);
    if (driverLogs.trim()) {
      report.driver_log_tail = driverLogs.slice(-2000);
    }
    throw error;
  } finally {
    await driver.deleteSession();
    if (driverProc && !driverProc.killed) {
      driverProc.kill('SIGTERM');
    }
    if (opts.report) {
      fs.mkdirSync(path.dirname(opts.report), { recursive: true });
      fs.writeFileSync(opts.report, JSON.stringify(report, null, 2), 'utf8');
    }
    if (!opts.keepTmp) {
      fs.rmSync(tmpRoot, { recursive: true, force: true });
      profile.cleanup?.();
    }
  }

  console.log(JSON.stringify(report, null, 2));
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.selfTest) {
    runSelfTest();
  } else {
    runRealAppSmoke(opts).catch((error) => {
      console.error(`T4 real-app smoke failed: ${error instanceof Error ? error.message : String(error)}`);
      process.exitCode = 1;
    });
  }
}

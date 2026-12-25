import { afterEach, describe, expect, it } from 'vitest';
import { resetLocaleForTests, setLocalePreference } from './i18n';
import { errorMessageText, jobFailureSentence, plainError, probeErrorSentence } from './plainError';

afterEach(() => {
  resetLocaleForTests();
});

const FALLBACK = 'LocalSR could not finish this.';

describe('plainError', () => {
  const table: Array<[string, unknown, string]> = [
    ['Error prefix', 'Error: Not enough free disk space', 'Not enough free disk space'],
    ['lowercase error prefix', 'error: disk full', 'disk full'],
    ['TypeError prefix', 'TypeError: x is undefined', 'x is undefined'],
    ['RuntimeError prefix', 'RuntimeError: CUDA out of memory', 'CUDA out of memory'],
    ['Uncaught prefix', 'Uncaught Error: boom', 'boom'],
    ['stacked prefixes', 'Error: network error: Error: refused', 'refused'],
    ['Error instance', new Error('Error: wrapped'), 'wrapped'],
    ['object with message', { message: 'OSError: no such file' }, 'no such file'],
    [
      'network failure',
      'network error: error sending request for url (https://x)',
      'Could not reach the download server. Check your internet connection and try again.',
    ],
    [
      'external ffmpeg encode',
      'Error: External FFmpeg failed during external_encode: [libx265 @ 0x55a] Cannot open encoder',
      'FFmpeg could not encode the video; try another codec or format.',
    ],
    [
      'raw ffmpeg stderr',
      '[avfilter @ 0x1234] Error initializing output stream\nConversion failed!',
      'Could not export the video with the chosen codec or format.',
    ],
    [
      'python traceback',
      'Traceback (most recent call last):\n  File "x.py", line 1\nValueError: bad input',
      'bad input',
    ],
    ['multi line', 'Error: first line\nsecond line', 'first line'],
    ['plain text stays', 'Out of GPU memory.', 'Out of GPU memory.'],
    ['word Error inside text stays', 'The Error: tab is open', 'The Error: tab is open'],
    ['empty string', '', FALLBACK],
    ['whitespace', '   ', FALLBACK],
    ['undefined', undefined, FALLBACK],
    ['prefix only', 'Error:', FALLBACK],
    ['object without message', {}, FALLBACK],
  ];
  it.each(table)('%s', (_name, raw, expected) => {
    expect(plainError(raw).message).toBe(expected);
  });

  it('never lets a code prefix through', () => {
    for (const [, raw] of table) {
      expect(plainError(raw).message).not.toMatch(/^(?:Uncaught\s+)?[\w.]*(?:Error|Exception):/i);
    }
  });

  it('keeps the raw text as the Copy details payload', () => {
    const raw = 'Error: External FFmpeg failed during external_encode: [libx265 @ 0x55a] boom';
    expect(plainError(raw).details).toBe(raw);
    expect(plainError(new Error('bad')).details).toContain('bad');
    expect(plainError('').details).toBe('');
  });

  it('takes a custom fallback', () => {
    expect(plainError('', 'The engine operation failed.').message).toBe(
      'The engine operation failed.',
    );
  });
});

describe('jobFailureSentence', () => {
  it('has one sentence for each code a host sends for a job that could not run at its turn', () => {
    expect(
      (
        [
          'memory_at_start',
          'source_changed',
          'path_not_allowed',
          'model_missing',
          'folder_not_writable',
          'cannot_run',
        ] as const
      ).map((code) => jobFailureSentence(code, { name: 'Harbour.jpg' })),
    ).toEqual([
      "There was not enough free memory when this job's turn came. Close other apps and try again, or choose a smaller model or size.",
      'Harbour.jpg was changed or moved after this job was added. Add it again.',
      'This file is no longer in a folder LocalSR may use. Add it again.',
      'The model for this job is no longer installed. Download it and add the job again.',
      "The folder for this result can't be written to any more. Choose another folder and add the job again.",
      'This job cannot run. Add it to the queue again.',
    ]);
    expect(jobFailureSentence(undefined, { name: 'x' })).toBe('');
  });
});

it('takes the Error message verbatim and stringifies non-Error values', () => {
  expect(errorMessageText(new Error('Error: raw\nsecond line'))).toBe('Error: raw\nsecond line');
  expect(errorMessageText('failure')).toBe('failure');
  expect(errorMessageText({ message: 'failure' })).toBe('[object Object]');
  expect(errorMessageText(null)).toBe('null');
});

describe('coded backend errors and localization', () => {
  it('still recognises the lowercase English detail that older builds stored', async () => {
    expect(plainError('the inference engine is not ready').message).toBe(
      'The inference engine is not ready.',
    );
    await setLocalePreference('de');
    expect(plainError('that model is not being downloaded').message).not.toMatch(
      /that model is not being downloaded/,
    );
  });

  it('translates coded Rust and Python errors while preserving raw English detail', () => {
    const simple = plainError({
      code: 'errors.host.updateInstalling',
      detail: 'An update is being installed',
    });
    expect(simple).toEqual({
      message: 'An update is being installed',
      details: 'An update is being installed',
    });

    const parameterized = plainError({
      code: 'errors.host.modelNotInstalled',
      params: { name: 'SPAN' },
      detail: 'SPAN is not installed.',
    });
    expect(parameterized).toEqual({
      message: 'SPAN is not installed.',
      details: 'SPAN is not installed.',
    });

    const worker = plainError({
      code: 'errors.worker.jobAlreadyRunning',
      detail: 'A job is already running.',
    });
    expect(worker).toEqual({
      message: 'A job is already running.',
      details: 'A job is already running.',
    });

    // Unknown codes fall back to detail rather than leaking raw key strings.
    const unknown = plainError({
      code: 'errors.host.futureCode',
      detail: 'Something new happened.',
    });
    expect(unknown).toEqual({
      message: 'Something new happened.',
      details: 'Something new happened.',
    });
  });

  it('says a refused checkpoint wholly in the UI language, keeping the file name (D2-12)', () => {
    setLocalePreference('de');
    const coded = plainError({
      code: 'errors.host.unreadableCheckpoint',
      params: { name: 'zufall.safetensors' },
      detail: 'zufall.safetensors is not a model file LocalSR can read.',
    });
    expect(coded.message).toBe('zufall.safetensors ist keine Modelldatei, die LocalSR lesen kann.');
    expect(coded.details).toBe('zufall.safetensors is not a model file LocalSR can read.');
    // The engine sends the same sentence uncoded; the known English sentence maps to the key.
    expect(plainError('Modelle ü/kaputt.pth is not a model file LocalSR can read.').message).toBe(
      'Modelle ü/kaputt.pth ist keine Modelldatei, die LocalSR lesen kann.',
    );
    expect(
      plainError('bild.pth is no longer where it was. Choose the model file again.').message,
    ).toBe('bild.pth ist nicht mehr am bisherigen Ort. Wähle die Modelldatei erneut.');
  });

  it('names only the active OS reveal action in errors.host.fileTypeNotOpened', () => {
    const original = Object.getOwnPropertyDescriptor(navigator, 'platform');
    const setPlatform = (value: string) =>
      Object.defineProperty(navigator, 'platform', { value, configurable: true });
    try {
      setPlatform('MacIntel');
      const mac = plainError({
        code: 'errors.host.fileTypeNotOpened',
        detail: 'This file type is not opened from LocalSR; use Show in Finder instead.',
      });
      expect(mac.message).toBe(
        'This file type is not opened from LocalSR; use Show in Finder instead.',
      );
      expect(mac.message).not.toContain('Show in folder');

      setPlatform('Win32');
      const win = plainError({
        code: 'errors.host.fileTypeNotOpened',
        detail: 'This file type is not opened from LocalSR; use Show in folder instead.',
      });
      expect(win.message).toBe(
        'This file type is not opened from LocalSR; use Show in folder instead.',
      );
      expect(win.message).not.toContain('Finder');

      // Legacy combined English string from older hosts still resolves to the active OS action.
      expect(
        plainError(
          'This file type is not opened from LocalSR; use Show in Finder or Show in folder instead.',
        ).message,
      ).toBe('This file type is not opened from LocalSR; use Show in folder instead.');

      setPlatform('Linux x86_64');
      setLocalePreference('de');
      expect(
        plainError({
          code: 'errors.host.fileTypeNotOpened',
          detail: 'This file type is not opened from LocalSR; use Show in folder instead.',
        }).message,
      ).toBe(
        'Dieser Dateityp wird nicht direkt aus LocalSR geöffnet; stattdessen „Im Ordner zeigen“ verwenden.',
      );

      setPlatform('MacIntel');
      setLocalePreference('zh-CN');
      expect(
        plainError({
          code: 'errors.host.fileTypeNotOpened',
          detail: 'This file type is not opened from LocalSR; use Show in Finder instead.',
        }).message,
      ).toBe('此文件类型无法从 LocalSR 直接打开，请改用“在 Finder 中显示”。');
    } finally {
      if (original) Object.defineProperty(navigator, 'platform', original);
      else delete (navigator as unknown as Record<string, unknown>).platform;
    }
  });

  it('translates coded errors, pattern matchers, job failures, and probe errors in pseudo-locale', () => {
    const storage = new Map<string, string>([['localsr.i18n.pseudo', '1']]);
    const prevStorage = globalThis.localStorage;
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      value: {
        getItem: (k: string) => storage.get(k) ?? null,
        setItem: (k: string, v: string) => storage.set(k, v),
        removeItem: (k: string) => storage.delete(k),
      },
    });
    try {
      setLocalePreference('pseudo');
      const coded = plainError({
        code: 'errors.host.modelNotInstalled',
        params: { name: 'SPAN' },
        detail: 'SPAN is not installed.',
      });
      expect(coded.message).toMatch(/^\[.*SPAN.*\]$/);
      expect(coded.details).toBe('SPAN is not installed.');

      const net = plainError('network error: error sending request for url (https://x)');
      expect(net.message).toMatch(/^\[.+\]$/);
      expect(net.details).toContain('error sending request');

      expect(jobFailureSentence('source_changed', { name: 'Harbour.jpg' })).toMatch(
        /^\[.*Harbour\.jpg.*\]$/,
      );
      expect(probeErrorSentence({ name: 'Clip.mp4', probe_error_code: 'no_video' })).toMatch(
        /^\[.*Clip\.mp4.*\]$/,
      );
    } finally {
      Object.defineProperty(globalThis, 'localStorage', {
        configurable: true,
        value: prevStorage,
      });
    }
  });
});

describe('download and update errors from the host (bug hunt F3, F4)', () => {
  it('translates the name-prefixed download error the model page shows (F3)', () => {
    setLocalePreference('de');
    // The rejected download_model invoke carries with_model_name()'s text (downloads.rs).
    expect(plainError('HAT-S ×4: not enough disk space to finish downloading').message).toBe(
      'HAT-S ×4: Nicht genug Speicherplatz, um den Download abzuschließen.',
    );
    expect(
      plainError(
        'HAT-S ×4: the model folder cannot be written to; check its permissions or choose another folder',
      ).message,
    ).toBe(
      'HAT-S ×4: In den Modellordner kann nicht geschrieben werden. Prüfe seine Berechtigungen oder wähle einen anderen Ordner.',
    );
    // An unknown message after a name stays as it was.
    expect(plainError('HAT-S ×4: something new went wrong').message).toBe(
      'HAT-S ×4: something new went wrong',
    );
  });

  it('shows a disk that filled up during a download as the disk-space sentence (F4)', () => {
    const raw = 'I/O error: No space left on device (os error 28)';
    expect(plainError(raw).message).toBe('Not enough disk space to finish downloading.');
    expect(plainError(raw).details).toBe(raw);
    expect(
      plainError('I/O error: There is not enough space on the disk. (os error 112)').message,
    ).toBe('Not enough disk space to finish downloading.');
    setLocalePreference('de');
    expect(plainError(raw).message).toBe(
      'Nicht genug Speicherplatz, um den Download abzuschließen.',
    );
    setLocalePreference('zh-CN');
    expect(plainError(raw).message).toBe('磁盘空间不足，无法完成下载。');
  });

  // Messages the Rust updater (updates.rs) returns as errors or puts in UpdateStatus.message,
  // which UpdatePanel and UpdateNotice show through InlineMessage.
  const updater = [
    'Not enough free disk space to download and install this update',
    'Update size or checksum verification failed',
    'Update download cancelled',
    'Finish processing, cancellation and model downloads before installing',
    'Discard the downloaded update before changing channels',
    'This release does not match the installed backend, channel or worker protocol',
    'This release is not newer than the installed version',
    'An update operation is already running',
    'An engine installation is already running',
    'Update exceeded its declared download size',
    'The signed release statement does not match this update or this build',
    'Update recovery is pending; restart LocalSR before changing or discarding updates',
    'The staged update belongs to a different release; download the update again',
  ];

  for (const locale of ['de', 'zh-CN'] as const) {
    it(`translates every updater error in ${locale} (F4)`, () => {
      setLocalePreference(locale);
      for (const raw of updater) {
        const shown = plainError(raw).message;
        expect(shown, raw).not.toBe(raw);
        expect(shown, raw).not.toBe(`${raw}.`);
      }
    });
  }
});

describe('a Remove objects mask over the whole photo (GUI R2 C2-05)', () => {
  const en =
    'Leave part of the photo unpainted: Remove objects fills the painted area from the rest of the photo.';
  it.each([
    en,
    'remove stage (migan) failed: Classic fill needs some unmasked pixels in the window.',
    'Classic fill needs some unmasked pixels in the window.',
  ])('reads %s as one translated sentence', (raw) => {
    expect(plainError(raw).message).toBe(en);
    setLocalePreference('de');
    expect(plainError(raw).message).toBe(
      'Lass einen Teil des Fotos unbemalt: „Objekte entfernen“ füllt die bemalte Fläche aus dem Rest des Fotos.',
    );
  });
});

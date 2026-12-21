import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { backendDetail, backendTitle, editProgressDetail, outputFallbackText } from './backendText';
import { resetLocaleForTests, setLocalePreference } from './i18n';
import { plainError } from './plainError';
import { downloadFailureText } from './downloadProgress';

describe('backend text in German', () => {
  beforeEach(() => setLocalePreference('de'));
  afterEach(resetLocaleForTests);

  it.each([
    ['Editing', 'Bearbeiten'],
    ['Moving models', 'Modelle werden verschoben'],
    ['Loading video model', 'Videomodell wird geladen'],
    ['Removing JPEG artifacts · stage 1/2', 'JPEG-Artefakte werden entfernt · Phase 1/2'],
    ['Step 2 of 3 · Noise', 'Schritt 2 von 3 · Rauschen'],
  ])('translates status title %s', (raw, expected) => expect(backendTitle(raw)).toBe(expected));

  it.each([
    [
      'Frame 1 of 24 · ETA: measuring first tile…',
      'Frame 1 von 24 · Restzeit: erste Kachel wird gemessen …',
    ],
    ['Writing a 6,400 × 4,800 PNG (31 MP).', 'PNG mit 6.400 × 4.800 (31 MP) wird geschrieben.'],
    ['The LZW TIFF was read at 8 bits.', 'Die LZW-TIFF-Datei wurde mit 8 Bit eingelesen.'],
    [
      'Tile size reduced from 512 to 256 after running out of memory.',
      'Kachelgröße wegen Speichermangels von 512 auf 256 verkleinert.',
    ],
    [
      'Needs 7.5 GB free GPU memory. About 5.2 GB is free now.',
      'Benötigt 7,5 GB freien Grafikspeicher. Zurzeit sind etwa 5,2 GB frei.',
    ],
    [
      'Text encoder and VAE ran on the GPU. Lightning: 4 steps.',
      'Textencoder und VAE wurden auf der GPU ausgeführt. Lightning: 4 Schritte.',
    ],
    [
      'Your AMD Radeon RX 7900 XT can run LocalSR much faster with the DirectML edition.',
      'Deine AMD Radeon RX 7900 XT kann LocalSR mit der DirectML-Ausgabe deutlich schneller ausführen.',
    ],
    [
      'Preparing for this Mac (once) · 65%',
      'Wird für diesen Mac vorbereitet (einmalig) · 65\u00a0%',
    ],
    [
      'Unrecognized technical failure. details follow',
      'Unrecognized technical failure. details follow',
    ],
  ])('translates status detail %s', (raw, expected) => expect(backendDetail(raw)).toBe(expected));

  it('translates a model suggested after a memory refusal', () => {
    expect(
      backendDetail(
        'Edit needs 32 GB of memory on this Mac. Qwen Image Edit 2511 · Q2_K would fit at 512 px. Pick it under Change…, then retry.',
      ),
    ).toBe(
      'Bearbeiten benötigt auf diesem Mac 32 GB Speicher. Qwen Image Edit 2511 · Q2_K würde mit 512 px passen. Wähle das Modell unter „Ändern…“ und versuche es erneut.',
    );
    expect(backendDetail('Use Fix.')).toBe('Verwende „Korrektur“.');
  });

  it('uses the host phase code even if the engine supplies no English detail', () => {
    expect(
      editProgressDetail({ detail_phase: 'editing', detail_completed: 2, detail_total: 4 }),
    ).toBe('Bearbeiten · Schritt 2 von 4');
  });

  it('uses the output kind, count and path without displaying a raw sentence', () => {
    expect(
      outputFallbackText({
        kind: 'file',
        count: 2,
        folder: '/folder',
        message: 'unused host detail',
      }),
    ).toBe(
      '2 Dateien können nicht neben ihren Originalen gespeichert werden und werden deshalb in /folder gespeichert.',
    );
  });

  it('localizes model download disk errors and keeps the original technical copy', () => {
    const raw = 'Not enough disk space to finish downloading.';
    expect(plainError(raw)).toEqual({
      message: 'Nicht genug Speicherplatz, um den Download abzuschließen.',
      details: raw,
    });
    expect(
      downloadFailureText(
        {
          modelId: 'm',
          name: 'SPAN',
          reason: 'disk_full',
          done: 0,
          total: 10,
          message: 'not enough disk space to finish downloading',
        },
        false,
      ).detail,
    ).toBe('Nicht genug Speicherplatz, um den Download abzuschließen.');
  });

  it('returns an empty string when backend text is absent', () => {
    expect(backendDetail(undefined)).toBe('');
    expect(backendDetail(null)).toBe('');
    expect(backendTitle(undefined)).toBe('');
    expect(backendTitle(null)).toBe('');
  });
});

import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  backendDetail,
  backendTitle,
  cudaUnavailableText,
  editProgressDetail,
  outputFallbackText,
} from './backendText';
import { setExpandRun } from './expandStore';
import { resetLocaleForTests, setLocalePreference } from './i18n';
import { plainError } from './plainError';
import { downloadFailureText } from './downloadProgress';

describe('backend text in German', () => {
  beforeEach(() => setLocalePreference('de'));
  afterEach(resetLocaleForTests);

  it.each([
    [
      'Subtitles incompatible with MP4 were omitted.',
      'Untertitel, die MP4 nicht speichern kann, wurden weggelassen.',
    ],
    [
      'Bitmap subtitles cannot be stored in WebM and were omitted.',
      'Bild-Untertitel lassen sich in WebM nicht speichern und wurden weggelassen.',
    ],
    [
      'Subtitles could not be encoded by the selected video encoder and were omitted.',
      'Untertitel konnten vom gewählten Videoencoder nicht kodiert werden und wurden weggelassen.',
    ],
    [
      'Subtitles could not be carried on this system-codec export route and were omitted.',
      'Untertitel konnten auf diesem System-Codec-Exportweg nicht übernommen werden und wurden weggelassen.',
    ],
    [
      'The 6-channel audio was mixed down to stereo on this export route.',
      'Der 6-Kanal-Ton wurde auf diesem Exportweg auf Stereo heruntergemischt.',
    ],
    [
      'The 8-channel audio was mixed down to 5.1 on this export route.',
      'Der 8-Kanal-Ton wurde auf diesem Exportweg auf 5.1 heruntergemischt.',
    ],
    [
      'The disk ran out of room while the sound and captions were added, so the video was saved without them. Adding them needs about 1.2 GB more free space.',
      'Beim Hinzufügen von Ton und Untertiteln war der Datenträger voll, daher wurde das Video ohne sie gespeichert. Dafür werden etwa 1.2 GB mehr freier Speicher benötigt.',
    ],
    [
      'No space was left on the disk to write in "/out" (12 MB free).',
      'Auf dem Datenträger war kein Platz mehr, um in „/out“ zu schreiben. Jetzt sind 12 MB frei.',
    ],
    [
      'Not enough free disk space in "/out": about 3 GB is needed, but only 1 GB is free, and 2 GB must stay free so the computer keeps working.',
      'Nicht genug freier Speicher in „/out“: Nötig sind etwa 3 GB, frei sind nur 1 GB, und 2 GB müssen frei bleiben, damit der Computer weiter funktioniert.',
    ],
  ])(
    'translates the video export and disk sentence %s (GUI test R2 B2-04, B2-06)',
    (raw, expected) => expect(backendDetail(raw)).toBe(expected),
  );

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
    ['Writing a 6,400 × 4,800 PNG (31 MP).', 'PNG mit 6400 × 4800 (31 MP) wird geschrieben.'],
    ['The LZW TIFF was read at 8 bits.', 'Die LZW-TIFF-Datei wurde mit 8 Bit eingelesen.'],
    [
      'Trying another video encoder because the hardware encoder is unavailable.',
      'Ein anderer Videoencoder wird verwendet, weil der Hardwareencoder nicht verfügbar ist.',
    ],
    [
      'Windows has no usable HEVC encoder. Install the HEVC Video Extensions from the Microsoft Store, or choose H.264 or AV1.',
      'Windows hat keinen verfügbaren HEVC-Encoder. Installiere die HEVC-Videoerweiterungen aus dem Microsoft Store oder wähle H.264 oder AV1.',
    ],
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
      'Deine AMD Radeon RX 7900 XT kann LocalSR mit der DirectML-Edition deutlich schneller ausführen.',
    ],
    [
      'Preparing for this Mac (once) · 65%',
      'Wird für diesen Mac vorbereitet (einmalig) · 65\u00a0%',
    ],
    [
      'FBCNN runs on the CPU because NVIDIA GeForce GTX 850M (DirectML) gives different results.',
      'FBCNN läuft auf der CPU, weil NVIDIA GeForce GTX 850M (DirectML) andere Ergebnisse liefert.',
    ],
    [
      'Running on the standard path: the faster one is being prepared in the background for the next photos.',
      'Der Standardpfad wird verwendet: Der schnellere Pfad wird im Hintergrund für die nächsten Fotos vorbereitet.',
    ],
    [
      'Install FFmpeg on this computer and select it under Settings › Storage › External FFmpeg, or convert the video to AV1, VP9 or FFV1 first.',
      'Installiere FFmpeg auf diesem Computer und wähle es unter Einstellungen › Speicher › Externes FFmpeg aus, oder wandle das Video zuerst in AV1, VP9 oder FFV1 um.',
    ],
    [
      'Lightning editing isn’t available with this runtime. Turn Lightning off.',
      'Bearbeiten mit Lightning ist mit dieser Laufzeitumgebung nicht verfügbar. Schalte Lightning aus.',
    ],
    [
      "Windows cannot encode the video's 44100 Hz audio as AAC. Choose AV1 under Output › Video format.",
      'Windows kann den Ton dieses Videos mit 44.100 Hz nicht als AAC kodieren. Wähle AV1 unter Ausgabe › Videoformat.',
    ],
    [
      '40 s so far; LocalSR continues on the CPU in 260 s if the test is not finished.',
      'Bisher 40 s. LocalSR macht in 260 s auf der CPU weiter, falls der Test noch läuft.',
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
      'Bearbeiten benötigt auf diesem Mac 32 GB Speicher. Qwen Image Edit 2511 · Q2_K würde mit 512 px passen. Wähle das Modell in der Liste „Bearbeitungsmodell“ und versuche es erneut.',
    );
    expect(backendDetail('Use Fix.')).toBe('Verwende „Hochskalieren“.');
  });

  it('translates the RAM FLUX.2 klein 4B needs on the CPU', () => {
    expect(
      backendDetail('FLUX.2 klein 4B needs about 9.0 GB of free RAM. About 5.6 GB is free now.'),
    ).toBe(
      'FLUX.2 klein 4B benötigt etwa 9,0 GB freien Arbeitsspeicher. Zurzeit sind etwa 5,6 GB frei.',
    );
  });

  it('translates the advice of a Flash memory refusal', () => {
    expect(
      backendDetail(
        'Kandinsky ImageSR 2.0 Flash Q8 needs 26.9 GB of free memory on this Mac. 14.0 GB is free now. Choose a smaller scale or Kandinsky ImageSR 2.0 Q8, which works in tiles.',
      ),
    ).toMatch(
      / Wähle eine kleinere Vergrößerung oder Kandinsky ImageSR 2\.0 Q8, das in Kacheln arbeitet\.$/,
    );
    expect(backendDetail('Choose Kandinsky ImageSR 2.0 Q8, which works in tiles.')).toBe(
      'Wähle Kandinsky ImageSR 2.0 Q8, das in Kacheln arbeitet.',
    );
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
    expect(cudaUnavailableText(undefined, true)).toBe('');
    expect(cudaUnavailableText(null, true)).toBe('');
  });

  it.each([
    [
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the DirectML engine on this computer.",
      true,
      'Deine NVIDIA GeForce GTX 850M liegt unter Compute Capability 7.5, die LocalSRs CUDA-Engine benötigt (Turing einschließlich der RTX-20-Serie oder neuer). LocalSR verwendet auf diesem Computer die DirectML-Engine.',
    ],
    [
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the DirectML engine on this computer.",
      false,
      'Deine NVIDIA GeForce GTX 850M liegt unter Compute Capability 7.5, die LocalSRs CUDA-Engine benötigt (Turing einschließlich der RTX-20-Serie oder neuer). Verwende auf diesem Computer die DirectML-Engine.',
    ],
    [
      "Your NVIDIA GeForce GTX 850M and NVIDIA GeForce GTX 960 are below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the ROCm engine on this computer.",
      true,
      'Deine NVIDIA GeForce GTX 850M and NVIDIA GeForce GTX 960 liegen unter Compute Capability 7.5, die LocalSRs CUDA-Engine benötigt (Turing einschließlich der RTX-20-Serie oder neuer). LocalSR verwendet auf diesem Computer die ROCm-Engine.',
    ],
    [
      "Your NVIDIA GeForce GTX 460 is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer), and cannot run DirectML (it needs Direct3D 12). Use the CPU engine (slower than a graphics card) on this computer.",
      true,
      'Deine NVIDIA GeForce GTX 460 liegt unter Compute Capability 7.5, die LocalSRs CUDA-Engine benötigt (Turing einschließlich der RTX-20-Serie oder neuer), und DirectML kann nicht ausgeführt werden (Direct3D 12 wird benötigt). LocalSR verwendet auf diesem Computer die CPU-Engine (langsamer als eine Grafikkarte).',
    ],
    [
      "Your NVIDIA driver (550.54) is older than 580, which LocalSR's CUDA engine needs for your NVIDIA GeForce RTX 3060. Update your NVIDIA driver, or use the DirectML engine on this computer.",
      true,
      'Dein NVIDIA-Treiber (550.54) ist älter als Version 580, die LocalSRs CUDA-Engine für deine NVIDIA GeForce RTX 3060 benötigt. LocalSR verwendet auf diesem Computer die DirectML-Engine; aktualisiere deinen NVIDIA-Treiber, um CUDA zu verwenden.',
    ],
    [
      'Your NVIDIA GeForce 8800 GT cannot run DirectML (it needs Direct3D 12). Use the CPU engine (slower than a graphics card) on this computer.',
      true,
      'Deine NVIDIA GeForce 8800 GT kann DirectML nicht ausführen (Direct3D 12 wird benötigt). LocalSR verwendet auf diesem Computer die CPU-Engine (langsamer als eine Grafikkarte).',
    ],
    [
      "Your NVIDIA GeForce GTX 1080 is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer); LocalSR's CUDA 12 (Legacy) AppImage runs it. Use the CPU engine (slower than a graphics card) on this computer.",
      false,
      'Deine NVIDIA GeForce GTX 1080 liegt unter Compute Capability 7.5, die LocalSRs CUDA-Engine benötigt (Turing einschließlich der RTX-20-Serie oder neuer); LocalSRs CUDA-12-AppImage (Legacy) unterstützt sie. Verwende auf diesem Computer die CPU-Engine (langsamer als eine Grafikkarte).',
    ],
    [
      "Your NVIDIA Tesla P100-PCIE-16GB is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the NVIDIA CUDA 12 engine on this computer.",
      true,
      'Deine NVIDIA Tesla P100-PCIE-16GB liegt unter Compute Capability 7.5, die LocalSRs CUDA-Engine benötigt (Turing einschließlich der RTX-20-Serie oder neuer). LocalSR verwendet auf diesem Computer die NVIDIA-CUDA-12-Engine.',
    ],
  ])('formats CUDA unavailability in German (active=%s)', (raw, active, expected) => {
    expect(cudaUnavailableText(raw, active)).toBe(expected);
  });
});

describe('progress wording of an Expand run', () => {
  afterEach(() => {
    setExpandRun(null);
    resetLocaleForTests();
  });
  const editing = (done: number, detail = '') => ({
    detail_phase: 'editing',
    detail_completed: done,
    detail_total: 4,
    detail,
  });

  it('keeps an ordinary edit line, and names the pass of a two-pass edit', () => {
    expect(editProgressDetail(editing(2, 'Editing · step 2 of 4'))).toBe('Editing · step 2 of 4');
    expect(editProgressDetail(editing(3, 'Editing · pass 1 of 2 · step 3 of 4'))).toBe(
      'Editing · pass 1 of 2 · step 3 of 4',
    );
  });
  it('says Expand to W × H and the step while an expand runs', () => {
    setExpandRun({ width: 5333, height: 3000 });
    expect(editProgressDetail(editing(2, 'Editing · step 2 of 4'))).toBe(
      'Expand to 5,333 × 3,000 · step 2 of 4',
    );
  });
  it('adds the pass when two passes run', () => {
    setExpandRun({ width: 5333, height: 3000 });
    expect(editProgressDetail(editing(3, 'Editing · pass 1 of 2 · step 3 of 4'))).toBe(
      'Expand to 5,333 × 3,000 · pass 1 of 2 · step 3 of 4',
    );
  });
  it('reads the raw engine line too', () => {
    expect(backendDetail('Editing · pass 2 of 2 · step 1 of 4')).toBe(
      'Editing · pass 2 of 2 · step 1 of 4',
    );
  });
  it('speaks German', () => {
    setLocalePreference('de');
    setExpandRun({ width: 5333, height: 3000 });
    expect(editProgressDetail(editing(3, 'Editing · pass 1 of 2 · step 3 of 4'))).toBe(
      'Erweitern auf 5.333 × 3.000 · Durchgang 1 von 2 · Schritt 3 von 4',
    );
    setExpandRun(null);
    expect(editProgressDetail(editing(3, 'Editing · pass 1 of 2 · step 3 of 4'))).toBe(
      'Bearbeiten · Durchgang 1 von 2 · Schritt 3 von 4',
    );
  });
});

describe('a source video that ended early (lane 457, R2-01)', () => {
  afterEach(resetLocaleForTests);

  it('says how many frames were read of how many, in the window language', () => {
    const note =
      'Source video ended early after 0.8 s of 2 s (9 of 24 frames); the file may be damaged.';
    expect(backendDetail(note)).toBe(
      'The video ended early: 9 of 24 frames could be read (0.8 s of 2 s). The file may be damaged.',
    );
    setLocalePreference('de');
    expect(backendDetail(note)).toBe(
      'Das Video endet zu früh: 9 von 24 Frames konnten gelesen werden (0.8 s von 2 s). Die Datei ist vielleicht beschädigt.',
    );
    expect(
      backendDetail('Source video ended early after 9 of 24 frames; the file may be damaged.'),
    ).toBe(
      'Das Video endet zu früh: 9 von 24 Frames konnten gelesen werden. Die Datei ist vielleicht beschädigt.',
    );
  });
});

describe('a file that is no video at all (lane 457, R2-03)', () => {
  afterEach(resetLocaleForTests);

  it('is called damaged in the window language, with no FFmpeg advice', () => {
    const raw = 'garbage.mp4 is damaged or is not a video format LocalSR can read.';
    expect(plainError(raw).message).toBe(
      'garbage.mp4 is damaged or is not a video file LocalSR can read.',
    );
    setLocalePreference('de');
    expect(plainError(raw).message).toBe(
      'garbage.mp4 ist beschädigt oder keine Videodatei, die LocalSR lesen kann.',
    );
  });
});

describe('status titles of a run with one stage (lane 457, R1-05)', () => {
  it('leaves out "stage 1/1" and keeps the count when there are more stages', () => {
    expect(backendTitle('Upscaling · stage 1/1')).toBe('Upscaling');
    expect(backendTitle('Removing JPEG artifacts · stage 1/2')).toBe(
      'Removing JPEG artifacts · stage 1/2',
    );
  });
});

describe('the size in the writing line (lane 457, R1-06)', () => {
  it('is written as the panel, the rows and the compare label write it', () => {
    expect(backendDetail('Writing a 3,200 × 2,400 PNG (7.7 MP).')).toBe(
      'Writing a 3200 × 2400 PNG (7.7 MP).',
    );
  });
});

describe('the engine reading a model file (A2-08)', () => {
  afterEach(resetLocaleForTests);
  const raw = (elapsed: number) =>
    `Reading fbcnn_color.pth. ${elapsed} s so far; the job stops in ${180 - elapsed} s if it is not ready.`;

  it('reads as progress without the file name, and names the limit only once it is slow', () => {
    expect(backendDetail(raw(0))).toBe('Reading the model file…');
    expect(backendDetail(raw(14))).toBe('Reading the model file…');
    expect(backendDetail(raw(20))).toBe(
      'Reading the model file is taking long (20 s). The job stops in 160 s if it is not done.',
    );
    for (const text of [backendDetail(raw(0)), backendDetail(raw(30))]) {
      expect(text).not.toContain('fbcnn_color.pth');
    }
  });

  it('is translated', () => {
    setLocalePreference('de');
    expect(backendDetail(raw(3))).toBe('Modelldatei wird gelesen …');
    expect(backendDetail(raw(30))).toContain('150 s');
  });
});

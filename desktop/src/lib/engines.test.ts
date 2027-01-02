import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import {
  benchmarkGpuEngine,
  engineDisplayName,
  engineErrorActions,
  engineListRows,
  engineShortName,
  engineUsable,
  isGpuBackend,
  nvidiaEngineBlocked,
  plainEngineError,
  recommendedEngineOffer,
} from './engines';

describe('benchmarkGpuEngine', () => {
  const { engines: demoEngines, capabilities } = demoSnapshot();
  const engines = demoEngines!;
  const recommend = (backend: string, cuda_unavailable_reason: string | null = null) => ({
    ...engines,
    recommendation: { backend, adapter_name: 'Card', cuda_unavailable_reason },
  });

  it('names the recommended engine while the CPU engine runs', () => {
    expect(benchmarkGpuEngine(engines, capabilities)).toBe('cuda');
    expect(benchmarkGpuEngine(recommend('directml'), capabilities)).toBe('directml');
    expect(benchmarkGpuEngine(recommend('directml', 'Kepler card'), capabilities)).toBe('directml');
  });

  it('is silent when no graphics card engine helps', () => {
    // The host recommends the CPU for Intel integrated graphics, whatever the worker suggests.
    const intel = {
      ...capabilities,
      gpu_suggestion: { name: 'Intel(R) UHD Graphics 620', download: 'DirectML' as const },
    };
    expect(benchmarkGpuEngine(recommend('cpu'), intel)).toBeNull();
    expect(benchmarkGpuEngine(recommend('cpu', 'Fermi card'), capabilities)).toBeNull();
  });

  it('knows that the CPU engine measures Intel graphics through OpenVINO', () => {
    const openvino = { ...capabilities.devices[0], id: 'openvino:GPU', type: 'openvino' };
    const devices = [...capabilities.devices, openvino];
    const arc = {
      ...engines,
      recommendation: { backend: 'directml', adapter_name: 'Intel Arc A770 Graphics' },
    };
    expect(benchmarkGpuEngine(arc, { devices })).toBeNull();
    // Without Intel's compute driver there is no OpenVINO device, and the card is left out.
    expect(benchmarkGpuEngine(arc, capabilities)).toBe('directml');
    // An integrated Intel OpenVINO device alone does not cover a discrete Arc card.
    const openvinoIgpu = {
      ...capabilities.devices[0],
      id: 'openvino:0',
      type: 'openvino',
      is_integrated: true,
    };
    expect(benchmarkGpuEngine(arc, { devices: [...capabilities.devices, openvinoIgpu] })).toBe(
      'directml',
    );
    // An NVIDIA card beside Intel integrated graphics is still left out.
    expect(benchmarkGpuEngine(engines, { devices })).toBe('cuda');
  });

  it('is silent when the card is measured already or its engine cannot be installed', () => {
    expect(benchmarkGpuEngine({ ...engines, active_backend: 'cuda' }, capabilities)).toBeNull();
    const cuda = { ...capabilities.devices[0], id: 'cuda:0', type: 'cuda' };
    expect(benchmarkGpuEngine(engines, { devices: [cuda, ...capabilities.devices] })).toBeNull();
    expect(benchmarkGpuEngine(undefined, capabilities)).toBeNull();
    expect(benchmarkGpuEngine({ ...engines, supported: false }, capabilities)).toBeNull();
    expect(benchmarkGpuEngine({ ...engines, managed_by_store: true }, capabilities)).toBeNull();
    expect(
      benchmarkGpuEngine({ ...engines, configured: false, catalog: [] }, capabilities),
    ).toBeNull();
  });
});

describe('engine helpers', () => {
  it('formats display and short names for every backend', () => {
    expect(engineDisplayName('cpu')).toBe('CPU');
    expect(engineDisplayName('directml')).toBe('DirectML');
    expect(engineDisplayName('cuda')).toBe('NVIDIA CUDA');
    expect(engineDisplayName('rocm')).toBe('AMD ROCm');
    expect(engineDisplayName('xpu')).toBe('Intel XPU');
    expect(engineShortName('cuda')).toBe('NVIDIA');
    expect(engineShortName('rocm')).toBe('AMD');
    expect(engineShortName('xpu')).toBe('Intel XPU');
    expect(engineShortName('directml')).toBe('DirectML');
    expect(isGpuBackend('xpu')).toBe(true);
    expect(engineDisplayName('cuda12')).toBe('NVIDIA CUDA 12');
    expect(engineShortName('cuda12')).toBe('NVIDIA CUDA 12');
    expect(isGpuBackend('cuda12')).toBe(true);
  });

  it('keeps the CUDA 12 engine of the Legacy edition on Pascal and Volta, and rules out the main one', () => {
    const snapshot = demoSnapshot();
    const reason =
      "Your NVIDIA Tesla V100-SXM2-16GB is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the NVIDIA CUDA 12 engine on this computer.";
    const engines = {
      ...snapshot.engines!,
      bundled_backend: 'cuda12',
      active_backend: 'cuda12',
      recommendation: {
        backend: 'cuda12',
        adapter_name: 'Tesla V100-SXM2-16GB',
        cuda_unavailable_reason: reason,
      },
      installed: [
        {
          id: 'bundled',
          backend: 'cuda12',
          bundled: true,
          active: true,
          path: '/engine',
        },
      ],
    };
    expect(nvidiaEngineBlocked(engines, 'cuda')).toBe(true);
    expect(nvidiaEngineBlocked(engines, 'cuda12')).toBe(false);
    // Its own engine is what it recommends: nothing to download.
    expect(recommendedEngineOffer(engines, snapshot.settings)).toBeNull();
    const rows = engineListRows(engines);
    expect(rows.find((row) => row.backend === 'cuda')).toBeUndefined();
    const legacy = rows.find((row) => row.backend === 'cuda12');
    expect(legacy?.active).toBe(true);
    expect(legacy?.unavailable).toBe(false);

    // Kepler in the Legacy edition, or Pascal in the main one: neither NVIDIA engine runs.
    const cpu = {
      ...engines,
      recommendation: { ...engines.recommendation, backend: 'cpu' },
    };
    expect(nvidiaEngineBlocked(cpu, 'cuda')).toBe(true);
    expect(nvidiaEngineBlocked(cpu, 'cuda12')).toBe(true);
    expect(engineListRows(cpu).find((row) => row.backend === 'cuda12')?.unavailable).toBe(true);
    // No reason: nothing is ruled out.
    expect(
      nvidiaEngineBlocked(
        {
          ...engines,
          recommendation: { ...engines.recommendation, cuda_unavailable_reason: null },
        },
        'cuda',
      ),
    ).toBe(false);
  });

  it('offers the recommended GPU engine only after setup and when not installed or dismissed', () => {
    const snapshot = demoSnapshot();
    const offer = recommendedEngineOffer(snapshot.engines, snapshot.settings);
    expect(offer?.backend).toBe('cuda');
    expect(offer?.currentEngine).toBe('CPU');
    expect(offer?.message).toBe('NVIDIA engine for NVIDIA GeForce RTX 4070 · 4.6 GB download');

    expect(
      recommendedEngineOffer(snapshot.engines, {
        ...snapshot.settings,
        privacy_choice_made: false,
      }),
    ).toBeNull();

    expect(
      recommendedEngineOffer(snapshot.engines, {
        ...snapshot.settings,
        gpu_download_notice_dismissed: true,
      }),
    ).toBeNull();

    expect(
      recommendedEngineOffer(
        {
          ...snapshot.engines!,
          installed: [
            ...snapshot.engines!.installed,
            {
              id: 'windows-x86_64-cuda-demo',
              backend: 'cuda',
              bundled: false,
              active: false,
              path: '/engines/cuda',
            },
          ],
        },
        snapshot.settings,
      ),
    ).toBeNull();

    expect(
      recommendedEngineOffer(
        {
          ...snapshot.engines!,
          managed_by_store: true,
        },
        snapshot.settings,
      ),
    ).toBeNull();
  });

  it('does not invent a download size or promise an unusable engine', () => {
    const snapshot = demoSnapshot();
    const engines = snapshot.engines!;
    const noSize = { ...engines, catalog: [] };
    const offer = recommendedEngineOffer(noSize, snapshot.settings);
    expect(offer?.message).toBe('NVIDIA engine for NVIDIA GeForce RTX 4070');
    expect(offer?.currentEngine).toBe('CPU');
    for (const installed of [
      [],
      [{ ...engines.installed[0], needs_reinstall: true }],
      [{ ...engines.installed[0], awaiting_file_list: true }],
    ]) {
      const offer = recommendedEngineOffer({ ...engines, installed }, snapshot.settings);
      expect(offer?.currentEngine).toBeUndefined();
    }
    expect(
      recommendedEngineOffer({ ...engines, active_backend: 'qnn' }, snapshot.settings),
    ).toBeNull();
  });

  it('offers no DirectML engine to the Windows ROCm edition, which carries DirectML', () => {
    const snapshot = demoSnapshot();
    const amd = {
      ...snapshot.engines!,
      recommendation: { backend: 'directml', adapter_name: 'AMD Radeon RX 7900 XTX' },
    };
    expect(recommendedEngineOffer(amd, snapshot.settings)?.backend).toBe('directml');
    expect(
      recommendedEngineOffer({ ...amd, bundled_backend: 'rocm' }, snapshot.settings),
    ).toBeNull();
    expect(
      recommendedEngineOffer({ ...amd, active_backend: 'rocm' }, snapshot.settings),
    ).toBeNull();
  });

  it('offers no DirectML engine to the Windows Intel XPU edition, which carries DirectML', () => {
    const snapshot = demoSnapshot();
    const intel = {
      ...snapshot.engines!,
      recommendation: { backend: 'directml', adapter_name: 'Intel(R) Arc(TM) A770 Graphics' },
    };
    expect(recommendedEngineOffer(intel, snapshot.settings)?.backend).toBe('directml');
    expect(
      recommendedEngineOffer({ ...intel, bundled_backend: 'xpu' }, snapshot.settings),
    ).toBeNull();
    expect(
      recommendedEngineOffer({ ...intel, active_backend: 'xpu' }, snapshot.settings),
    ).toBeNull();
  });

  it('offers no DirectML engine to Windows ROCm or Intel XPU even when a blocked NVIDIA GPU sets cuda_unavailable_reason', () => {
    const snapshot = demoSnapshot();
    const blocked = {
      ...snapshot.engines!,
      recommendation: {
        backend: 'directml',
        adapter_name: 'AMD Radeon RX 7900 XTX',
        cuda_unavailable_reason:
          'Your NVIDIA GeForce GTX 1060 cannot run the CUDA engine. Use DirectML instead.',
      },
    };
    // A CPU or CUDA copy still gets the DirectML offer with the CUDA-blocked explanation.
    expect(recommendedEngineOffer(blocked, snapshot.settings)?.backend).toBe('directml');
    for (const backend of ['rocm', 'xpu'] as const) {
      expect(
        recommendedEngineOffer({ ...blocked, bundled_backend: backend }, snapshot.settings),
      ).toBeNull();
      expect(
        recommendedEngineOffer({ ...blocked, active_backend: backend }, snapshot.settings),
      ).toBeNull();
    }
  });

  it("offers a moved portable folder this version's engine of the kind it brought", () => {
    const snapshot = demoSnapshot();
    const oldCuda = {
      id: 'windows-x86_64-cuda-old',
      backend: 'cuda',
      bundled: false,
      active: true,
      path: '/LocalSR-Data/next/engines/cuda',
    };
    const moved = {
      ...snapshot.engines!,
      active_backend: 'cuda',
      installed: [...snapshot.engines!.installed, oldCuda],
      offer_after_move: 'cuda',
    };
    const message =
      'Your NVIDIA engine came with an earlier version of LocalSR. Download the one for this version (4.6 GB).';
    expect(recommendedEngineOffer(moved, snapshot.settings)).toMatchObject({
      backend: 'cuda',
      message,
    });
    // Also when the first start's offer was turned down long ago, and when the old engine no
    // longer runs.
    const dismissed = { ...snapshot.settings, gpu_download_notice_dismissed: true };
    expect(recommendedEngineOffer(moved, dismissed)?.message).toBe(message);
    expect(
      recommendedEngineOffer(
        { ...moved, installed: [{ ...oldCuda, active: false, needs_reinstall: true }] },
        dismissed,
      )?.message,
    ).toBe(message);
    // Not before setup, and no more once this version's engine is installed.
    expect(
      recommendedEngineOffer(moved, { ...snapshot.settings, privacy_choice_made: false }),
    ).toBeNull();
    expect(
      recommendedEngineOffer(
        {
          ...moved,
          catalog: moved.catalog.map((entry) =>
            entry.backend === 'cuda' ? { ...entry, installed: true } : entry,
          ),
        },
        dismissed,
      ),
    ).toBeNull();
    // An installed copy reports no move: the first start's offer is as it was.
    expect(
      recommendedEngineOffer({ ...moved, offer_after_move: null }, snapshot.settings),
    ).toBeNull();
  });

  it('guides a copy without any engine to its own engine', () => {
    const snapshot = demoSnapshot();
    const cudaZip = {
      ...snapshot.engines!,
      active_backend: 'cuda',
      bundled_backend: 'cuda',
      installed: [],
      // A card the system names for DirectML: the copy still needs its own CUDA engine.
      recommendation: { backend: 'directml', adapter_name: 'NVIDIA GeForce GTX 1060' },
    };
    expect(recommendedEngineOffer(cudaZip, snapshot.settings)).toMatchObject({
      backend: 'cuda',
      message:
        'This copy has no engine yet. Download the NVIDIA engine (4.6 GB), or import its files under Settings › Performance › Engine.',
    });
    // An engine that needs reinstalling is no engine either.
    expect(
      recommendedEngineOffer(
        {
          ...cudaZip,
          installed: [
            {
              id: 'windows-x86_64-cuda-old',
              backend: 'cuda',
              bundled: false,
              active: false,
              path: '',
              needs_reinstall: true,
            },
          ],
        },
        snapshot.settings,
      )?.backend,
    ).toBe('cuda');
    expect(
      recommendedEngineOffer(cudaZip, {
        ...snapshot.settings,
        gpu_download_notice_dismissed: true,
      }),
    ).toBeNull();
  });

  it('offers the compatible engine when a CUDA copy has no usable engine', () => {
    const snapshot = demoSnapshot();
    for (const [backend, name] of [
      ['directml', 'DirectML'],
      ['cpu', 'CPU'],
    ]) {
      const reason = `The GeForce GTX 1070 cannot run this CUDA engine. Download the ${name} engine.`;
      const engines = {
        ...snapshot.engines!,
        active_backend: '',
        bundled_backend: 'cuda',
        installed: [],
        offer_after_move: 'cuda',
        recommendation: { backend, cuda_unavailable_reason: reason },
      };
      expect(recommendedEngineOffer(engines, snapshot.settings)).toMatchObject({
        backend,
        message: reason,
      });
    }
  });

  it('orders rows and marks active, installed, removable, and recommended engines', () => {
    const engines = structuredClone(demoSnapshot().engines!);
    engines.installed.push({
      id: 'windows-x86_64-directml-demo',
      backend: 'directml',
      bundled: false,
      active: false,
      path: '/engines/directml',
    });
    const rows = engineListRows(engines);
    expect(rows.map((row) => row.backend)).toEqual(['cuda', 'directml', 'cpu']);
    expect(rows[0]).toMatchObject({
      backend: 'cuda',
      recommended: true,
      installed: false,
      removable: false,
    });
    expect(rows[1]).toMatchObject({
      backend: 'directml',
      installed: true,
      active: false,
      removable: true,
    });
    expect(rows[2]).toMatchObject({
      backend: 'cpu',
      installed: true,
      active: true,
      bundled: true,
      removable: false,
    });
  });

  it('orders xpu after rocm and before cpu in engine rows', () => {
    const engines = structuredClone(demoSnapshot().engines!);
    engines.recommendation = { backend: 'cpu' };
    engines.catalog = [
      {
        backend: 'xpu',
        engine_id: 'linux-x86_64-xpu-080',
        version: '0.8.0-beta',
        size: 1,
        manifest_url: 'https://example.test/xpu/engine-payload.json',
        parts_count: 1,
        installed: false,
        active: false,
      },
      {
        backend: 'rocm',
        engine_id: 'linux-x86_64-rocm-080',
        version: '0.8.0-beta',
        size: 1,
        manifest_url: 'https://example.test/rocm/engine-payload.json',
        parts_count: 1,
        installed: false,
        active: false,
      },
    ];
    expect(engineListRows(engines).map((row) => row.backend)).toEqual(['rocm', 'xpu', 'cpu']);
  });

  it('maps technical error prefixes into plain wording', () => {
    expect(plainEngineError('network error: error sending request for url (https://x)')).toBe(
      'Could not reach the download server. Check your internet connection and try again.',
    );
    expect(plainEngineError('Error: Not enough free disk space')).toBe(
      'Not enough free disk space',
    );
  });

  it('counts an engine waiting for its file list as neither usable nor active', () => {
    const engines = structuredClone(demoSnapshot().engines!);
    const waiting = {
      id: 'windows-x86_64-cuda-070',
      backend: 'cuda',
      bundled: false,
      active: false,
      path: '',
      awaiting_file_list: true,
    };
    engines.installed.push(waiting, {
      id: 'old',
      backend: 'cuda',
      bundled: false,
      active: false,
      path: '',
      needs_reinstall: true,
    });
    engines.active_backend = 'cuda';
    const row = engineListRows(engines).find((item) => item.backend === 'cuda')!;
    expect(row.installedEntry?.id).toBe(waiting.id);
    expect(row.active).toBe(false);
    expect(engineUsable(waiting)).toBe(false);
    expect(engineUsable({ ...waiting, awaiting_file_list: false })).toBe(true);
  });

  it('offers no first-start download while an engine waits for its file list', () => {
    const snapshot = demoSnapshot();
    const waiting = {
      ...snapshot.engines!,
      bundled_backend: 'cuda',
      installed: [
        {
          id: 'windows-x86_64-cuda-070',
          backend: 'cuda',
          bundled: false,
          active: false,
          path: '',
          awaiting_file_list: true,
        },
      ],
    };
    expect(recommendedEngineOffer(waiting, snapshot.settings)).toBeNull();
  });

  it('prefers a verified engine when an older install also needs reinstall', () => {
    const engines = structuredClone(demoSnapshot().engines!);
    engines.installed.push(
      {
        id: 'old',
        backend: 'cuda',
        bundled: false,
        active: false,
        path: '',
        needs_reinstall: true,
      },
      { id: 'new', backend: 'cuda', bundled: false, active: true, path: '' },
    );
    expect(engineListRows(engines).find((row) => row.backend === 'cuda')?.installedEntry?.id).toBe(
      'new',
    );
  });

  it('qnn reads Snapdragon (QNN)', () => {
    expect(engineDisplayName('qnn')).toBe('Snapdragon (QNN)');
    expect(engineShortName('qnn')).toBe('Snapdragon');
  });

  it('no engine offer on a one-engine build', () => {
    const snapshot = demoSnapshot({ armQnn: true });
    const qnnEngines = {
      supported: true,
      managed_by_store: false,
      configured: true,
      active_backend: 'qnn',
      active_engine_id: 'windows-arm64-qnn-080',
      bundled_backend: 'qnn',
      installed: [
        {
          id: 'windows-arm64-qnn-080',
          backend: 'qnn',
          bundled: true,
          active: true,
          path: '/engines/qnn',
        },
      ],
      recommendation: { backend: 'qnn', adapter_name: 'Snapdragon X Elite NPU' },
      catalog: [],
      download: { stage: 'idle', backend: '', engine_id: '', downloaded: 0, total: 0 },
    };
    expect(recommendedEngineOffer(qnnEngines, snapshot.settings)).toBeNull();
    expect(engineListRows(qnnEngines).map((row) => row.label)).toEqual(['Snapdragon (QNN)']);
  });

  it('an unreachable error names both hosts', () => {
    const coded = {
      code: 'unreachable' as const,
      hosts: ['localsr.com', 'github.com'],
      portable_url: 'https://localsr.com/download/#portable',
    };
    expect(plainEngineError(coded)).toBe(
      'Could not reach localsr.com or github.com. Check your connection, or a firewall or antivirus that blocks them.',
    );
    expect(plainEngineError(JSON.stringify(coded))).toBe(
      'Could not reach localsr.com or github.com. Check your connection, or a firewall or antivirus that blocks them.',
    );
    expect(engineErrorActions(coded)).toEqual({
      unreachable: true,
      headline: 'Could not reach localsr.com or github.com.',
      detail: 'Check your connection, or a firewall or antivirus that blocks them.',
      hosts: ['localsr.com', 'github.com'],
      portableUrl: 'https://localsr.com/download/#portable',
      portableTitle: 'Opens the download page for the portable copy, which has its engine inside.',
    });
  });

  it('one host', () => {
    const coded = {
      code: 'unreachable' as const,
      hosts: ['localsr.com'],
      portable_url: 'https://localsr.com/download/#portable',
    };
    expect(plainEngineError(coded)).toBe(
      'Could not reach localsr.com. Check your connection, or a firewall or antivirus that blocks it.',
    );
    expect(engineErrorActions(coded)).toEqual({
      unreachable: true,
      headline: 'Could not reach localsr.com.',
      detail: 'Check your connection, or a firewall or antivirus that blocks it.',
      hosts: ['localsr.com'],
      portableUrl: 'https://localsr.com/download/#portable',
      portableTitle: 'Opens the download page for the portable copy, which has its engine inside.',
    });
  });

  it('an uncoded error keeps the old sentence', () => {
    expect(plainEngineError('network error: error sending request for url (https://x)')).toBe(
      'Could not reach the download server. Check your internet connection and try again.',
    );
    expect(
      engineErrorActions('network error: error sending request for url (https://x)'),
    ).toBeNull();
  });
});

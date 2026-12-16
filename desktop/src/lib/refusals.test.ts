import { describe, expect, it } from 'vitest';
import {
  ALTERNATIVE_COPY,
  formatDownloadAlternative,
  formatMemoryNeedGb,
  formatRefusal,
  resolveNextWorkingAction,
  type AlternativeCandidate,
} from './refusals';

const GIB = 1024 ** 3;
const GB_DEC = 1000 ** 3;

describe('SPEC §6 shared refusal copy and next working action', () => {
  it('formats every SPEC §6 refusal condition with exact copy and rounding rules', () => {
    expect(
      formatRefusal({
        kind: 'gpu_too_small',
        model: 'SeedVR2-3B Q4',
        neededBytes: 8 * GIB,
        cardBytes: 4 * GIB,
        alternative: ALTERNATIVE_COPY.videoBaseline('LocalSR Photo S'),
      }),
    ).toEqual({
      message:
        'SeedVR2-3B Q4 needs 8 GB of GPU memory. This card has 4 GB. Use Per frame with LocalSR Photo S.',
    });

    expect(
      formatRefusal({
        kind: 'busy_gpu',
        model: 'Kandinsky ImageSR 2.0 Q8',
        neededBytes: 4.5 * GIB,
        freeBytes: 3.1 * GIB,
        alternative: ALTERNATIVE_COPY.photoBaseline('LocalSR Photo M'),
      }),
    ).toEqual({
      message:
        'Kandinsky ImageSR 2.0 Q8 needs 4.5 GB of free GPU memory. 3.1 GB is free now. Use Faithful with LocalSR Photo M.',
    });

    expect(
      formatRefusal({
        kind: 'busy_mac',
        model: 'Kandinsky ImageSR 2.0 Q8',
        neededBytes: 6.0 * GIB,
        freeBytes: 4.2 * GIB,
        alternative: ALTERNATIVE_COPY.photoBaseline('LocalSR Photo S'),
      }),
    ).toEqual({
      message:
        'Kandinsky ImageSR 2.0 Q8 needs 6 GB of free memory on this Mac. 4.2 GB is free now. Use Faithful with LocalSR Photo S.',
    });

    expect(
      formatRefusal({
        kind: 'host_shortage',
        model: 'FLUX.2 klein Q4_0',
        neededBytes: 6.56 * GIB,
        freeBytes: 5.64 * GIB,
        alternative: 'Fix',
      }),
    ).toEqual({
      message: 'FLUX.2 klein Q4_0 needs 6.6 GB of free RAM. 5.6 GB is free now. Use Fix.',
    });

    expect(
      formatRefusal({
        kind: 'photo_method_unavailable',
        model: 'LocalSR Photo S',
      }),
    ).toEqual({
      message: 'Redraw isn’t available here. Use Faithful with LocalSR Photo S.',
    });

    expect(
      formatRefusal({
        kind: 'lower_size_passes',
        sizePx: 768,
        smallerPx: 512,
      }),
    ).toEqual({
      message: '768 px won’t fit right now. Use 512 px.',
    });

    expect(
      formatRefusal({
        kind: 'missing_disk_space',
        neededBytes: 2.5 * GB_DEC,
        freeBytes: 1.2 * GB_DEC,
        alternative: ALTERNATIVE_COPY.videoBaseline('LocalSR Photo M'),
      }),
    ).toEqual({
      message:
        'This download needs 2.5 GB of disk space. 1.2 GB is free. Use Per frame with LocalSR Photo M.',
    });

    expect(
      formatRefusal({
        kind: 'memory_changed_at_start',
        alternative: ALTERNATIVE_COPY.editAtSize('FLUX.2 klein Q4_0', 512),
      }),
    ).toEqual({
      message: 'There’s less free memory now. Use FLUX.2 klein Q4_0 at 512 px.',
    });

    expect(formatRefusal({ kind: 'no_route' })).toEqual({
      message: 'No model fits right now. Close other apps and check again.',
      actionLabel: 'Check again',
    });
  });

  it('rounds needs up and availability down, increasing precision when close', () => {
    expect(formatMemoryNeedGb(6.51 * GIB)).toBe('6.6');
    expect(formatMemoryNeedGb(8 * GIB)).toBe('8');

    // Close boundary: 6.04 GiB needed vs 6.01 GiB free must not print identical "6.0" / "6.0".
    const close = formatRefusal({
      kind: 'host_shortage',
      model: 'FLUX.2 klein Q4_0',
      neededBytes: 6.04 * GIB,
      freeBytes: 6.01 * GIB,
      alternative: 'Fix',
    });
    expect(close.message).toBe(
      'FLUX.2 klein Q4_0 needs 6.1 GB of free RAM. 6 GB is free now. Use Fix.',
    );

    // Even closer boundary within the same tenth (6.04 GiB needed vs 6.03 GiB free): steps to hundredths.
    const veryClose = formatRefusal({
      kind: 'busy_gpu',
      model: 'VOSR 2.0',
      neededBytes: 6.04 * GIB,
      freeBytes: 6.03 * GIB,
      alternative: ALTERNATIVE_COPY.photoBaseline('LocalSR Photo M'),
    });
    expect(veryClose.message).toContain('6.1 GB of free GPU memory. 6 GB is free now.');
  });

  it('resolves the next working action in SPEC §6 order without suggesting disabled or active options', () => {
    const candidates: AlternativeCandidate[] = [
      {
        id: 'reduce_gpu',
        label: 'Reduce GPU memory',
        admitted: true,
        installed: true,
        tier: 'smaller_plan',
        isReduceGpuMemory: true,
      },
      {
        id: 'blocked_smaller',
        label: 'Blocked size',
        admitted: false,
        installed: true,
        tier: 'smaller_size',
      },
      {
        id: 'q4_uninstalled',
        label: formatDownloadAlternative('SeedVR2-3B Q4', 2_496_669_038),
        admitted: true,
        installed: false,
        missingBytes: 2_496_669_038,
        tier: 'smaller_size',
      },
      {
        id: 'per_frame_installed',
        label: ALTERNATIVE_COPY.videoBaseline('LocalSR Photo M'),
        admitted: true,
        installed: true,
        tier: 'baseline',
      },
    ];

    // Reduce GPU memory is offered first when not already active.
    expect(resolveNextWorkingAction(candidates)?.id).toBe('reduce_gpu');

    // Never suggests "Reduce GPU memory" when already active; skips blocked candidates.
    const whenReduceActive = resolveNextWorkingAction(candidates, {
      reduceGpuMemoryActive: true,
    });
    expect(whenReduceActive?.id).toBe('q4_uninstalled');
    expect(whenReduceActive?.label).toBe('Download SeedVR2-3B Q4 · 2.5 GB');

    // Disk shortage prefers installed routes even if they are at a lower fallback tier.
    const onDiskShortage = resolveNextWorkingAction(candidates, {
      reduceGpuMemoryActive: true,
      diskShortage: true,
    });
    expect(onDiskShortage?.id).toBe('per_frame_installed');
  });
});

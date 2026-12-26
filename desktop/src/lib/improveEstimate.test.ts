import { describe, expect, it } from 'vitest';
import { partialMeasurement } from './improveEstimate';
import type { SpeedProbeProgress } from './types';

describe('measurement outcomes', () => {
  it('names a model that was missing after a partial measurement', () => {
    const progress: SpeedProbeProgress = {
      state: 'done',
      scope_key: 'p',
      done: 1,
      total: 1,
      fraction: 1,
      current_model_id: '',
      items: [
        { model_id: 'a', state: 'measured' },
        { model_id: 'b', state: 'missing' },
      ],
    };
    expect(partialMeasurement(progress, (id) => (id === 'b' ? 'Noise' : id))).toBe(
      '1 of 2 models measured today. Noise is not downloaded, so its time stays an estimate.',
    );
    expect(partialMeasurement({ ...progress, state: 'stopped' }, (id) => id)).toBe('');
  });
});

import { describe, expect, it } from 'vitest';

import { demoSnapshot } from './demo';
import { speedChoice, speedModeEffects } from './speedModes';
import type { CapabilityInfo } from './types';

const base = demoSnapshot().capabilities;

function capabilities(speed_modes?: { faster: boolean; finest: boolean }): CapabilityInfo {
  const gpu = {
    ...base.devices[0],
    id: 'cuda:0',
    type: 'cuda',
    ...(speed_modes ? { speed_modes } : {}),
  };
  return { ...base, devices: [gpu, ...base.devices] };
}

describe('speedModeEffects', () => {
  it('takes what the engine reports for the device', () => {
    expect(
      speedModeEffects(capabilities({ faster: false, finest: true }), 'cuda:0', false),
    ).toEqual({
      faster: false,
      finest: true,
    });
  });

  it('keeps the earlier rule for an engine that does not report it', () => {
    expect(speedModeEffects(capabilities(), 'cuda:0', false)).toEqual({
      faster: true,
      finest: true,
    });
    expect(speedModeEffects(capabilities(), 'cpu', false)).toEqual({
      faster: false,
      finest: false,
    });
    expect(speedModeEffects(capabilities(), 'cuda:0', true)).toEqual({
      faster: false,
      finest: false,
    });
  });
});

describe('speedChoice', () => {
  it('shows the saved speed only where it changes something', () => {
    expect(speedChoice('faster', { faster: true, finest: false })).toBe('faster');
    expect(speedChoice('faster', { faster: false, finest: true })).toBe('balanced');
    expect(speedChoice('finest', { faster: false, finest: true })).toBe('finest');
    expect(speedChoice(undefined, { faster: true, finest: true })).toBe('balanced');
  });
});

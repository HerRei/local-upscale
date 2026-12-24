import type { CapabilityInfo, SpeedMode, SpeedModeEffects } from './types';

const NONE: SpeedModeEffects = { faster: false, finest: false };
const BOTH: SpeedModeEffects = { faster: true, finest: true };

/**
 * What Faster and Finest change on the chosen device, as the engine reports it
 * (`inference.speed_mode_effects`). An engine that does not report it gets the earlier rule:
 * the CPU and a fixed route (`fixedRoute`: an ONNX Runtime GPU or an NPU) run one way, any
 * other device may change.
 */
export function speedModeEffects(
  capabilities: CapabilityInfo,
  deviceId: string,
  fixedRoute: boolean,
): SpeedModeEffects {
  if (deviceId === 'cpu' || fixedRoute) return NONE;
  const reported = capabilities.devices.find((device) => device.id === deviceId)?.speed_modes;
  return reported ? { faster: reported.faster, finest: reported.finest } : BOTH;
}

/** The speed the row shows: the saved one where it changes something here, else Balanced. */
export function speedChoice(saved: SpeedMode | undefined, effects: SpeedModeEffects): SpeedMode {
  if (saved === 'faster' && effects.faster) return 'faster';
  if (saved === 'finest' && effects.finest) return 'finest';
  return 'balanced';
}

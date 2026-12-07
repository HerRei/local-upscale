import { fireEvent, screen } from '@testing-library/svelte';

/** Comparison props that render the docked PatchBar inside PreviewPane (`PreviewPatch.svelte:895`). */
export const COMPARE_PATCH = {
  patchCompare: {
    aName: 'RealPLKSR Denoise',
    bName: 'SCUNet Color',
  },
} as const;

export const patchControls = () => screen.queryByRole('group', { name: 'Preview square controls' });

export const moveHandle = () =>
  screen.getByRole('button', { name: 'Drag handle to move preview square' });

export async function dragMoveHandle(
  from: [number, number],
  to: [number, number],
  pointerId = 1,
): Promise<void> {
  const handle = moveHandle();
  await fireEvent.pointerDown(handle, {
    pointerId,
    button: 0,
    clientX: from[0],
    clientY: from[1],
  });
  await fireEvent.pointerMove(handle, {
    pointerId,
    button: 0,
    clientX: to[0],
    clientY: to[1],
  });
  await fireEvent.pointerUp(handle, {
    pointerId,
    button: 0,
    clientX: to[0],
    clientY: to[1],
  });
}

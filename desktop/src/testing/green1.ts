import { screen, waitFor, within } from '@testing-library/svelte';
import type userEvent from '@testing-library/user-event';
import { expect } from 'vitest';

import { refreshSnapshot } from '../lib/api';

type User = ReturnType<typeof userEvent.setup>;

/** The link at the foot of a fix's popover options that opens the Model library. */
export const LIBRARY_LINK = /^(All \d+ models|Open in (?:the )?library)…$/;

/** Opens the current plan and run controls from the Enhance panel foot. */
export async function openAdvancedSettings(user: User): Promise<HTMLElement> {
  const trigger = document.querySelector('.foot-plan') as HTMLButtonElement;
  if (trigger.getAttribute('aria-expanded') !== 'true') await user.click(trigger);
  return screen.getByRole('group', { name: 'Advanced settings' });
}

/** Opens the Model library from the Upscale section's model picker. */
export async function openUpscalerLibrary(user: User): Promise<HTMLElement> {
  const upscale = screen.getByRole('region', { name: 'Upscale' });
  await user.click(await within(upscale).findByRole('button', { name: /^Upscale model/ }));
  await user.click(
    within(screen.getByRole('group', { name: 'Upscale model options' })).getByRole('button', {
      name: /^All \d+ models…$/,
    }),
  );
  return await screen.findByRole('dialog', { name: 'Model library' });
}

/** Opens the Model library from the Edit section's model picker. */
export async function openEditLibrary(user: User): Promise<HTMLElement> {
  const section = screen.getByRole('region', { name: 'Model plan' });
  await user.click(await within(section).findByRole('button', { name: /^Edit model/ }));
  await user.click(
    within(screen.getByRole('group', { name: 'Edit model options' })).getByRole('button', {
      name: /^All \d+ models…$/,
    }),
  );
  return await screen.findByRole('dialog', { name: 'Model library' });
}

/** Takes a model for this job from the library opened by `Choose others…`. */
export async function pickUpscaler(user: User, rowName: RegExp): Promise<void> {
  const library = await openUpscalerLibrary(user);
  await user.click(within(library).getByRole('button', { name: rowName }));
  await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
}

/** Tries an upscaler from the library on the photo; returns the preview square controls pill. */
export async function tryUpscalerOnPhoto(user: User, rowName: RegExp): Promise<HTMLElement> {
  const library = await openUpscalerLibrary(user);
  await user.click(within(library).getByRole('button', { name: rowName }));
  await user.click(within(library).getByRole('button', { name: 'Try on this photo' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
  await screen.findByRole('radiogroup', { name: 'Compare models' });
  return screen.getByRole('group', { name: 'Preview square controls' });
}

/**
 * Presses Preview in the status bar (it replaced the viewer's `Preview on photo` button) and
 * waits until it reads pressed and the host has answered the saved choice.
 */
export async function openPhotoPreview(user: User): Promise<void> {
  const button = () => document.querySelector('.foot-preview-btn') as HTMLButtonElement;
  await user.click(button());
  await waitFor(() => expect(button().getAttribute('aria-pressed')).toBe('true'));
  // Saving the choice makes the app ask the host for its state (the mocked api): let that answer
  // come first, so it cannot undo what a test changes next.
  await waitFor(() => expect(refreshSnapshot).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 20));
}

/** Content is the app's own menu (Photo, Illustration, Film, Old video): open it and choose. */
export async function chooseContent(
  user: User,
  value: 'photo' | 'illustration' | 'film' | 'old_video',
): Promise<void> {
  const names = {
    photo: /^(Photo|Video)/,
    illustration: /^(Illustration|Animation)/,
    film: /^Film/,
    old_video: /^Old video/,
  } as const;
  await user.click(screen.getByRole('button', { name: /^Content,/ }));
  const menu = screen.getByRole('menu', { name: 'Content' });
  await user.click(within(menu).getByRole('menuitemradio', { name: names[value] }));
}

/** Opens the inline controls of a selected fix. */
export async function openFixOptions(user: User, name: string): Promise<HTMLElement> {
  const row = screen.getByRole('checkbox', { name }).closest('.fix-row') as HTMLElement;
  const trigger = row.querySelector<HTMLButtonElement>('button.fix-value')!;
  if (trigger.getAttribute('aria-expanded') !== 'true') await user.click(trigger);
  return screen.getByRole('group', { name: `${name} options` });
}

/** The fix rows: Clean up for a photo, Clean up & detail for a frame-by-frame video. */
export function cleanUpGroup(): HTMLElement {
  return (
    screen.queryByRole('group', { name: 'Clean up' }) ??
    screen.getByRole('group', { name: 'Clean up & detail' })
  );
}

/**
 * Opens the Model library for the restore model at Same size. Your own file keeps the model line
 * and its `Choose others…`; otherwise the last ticked fix runs as the primary model, and its inline
 * options end in the library link.
 */
export async function openRestoreLibrary(user: User): Promise<HTMLElement> {
  const own = screen.queryByRole('button', { name: /^Upscale model/ });
  if (own) {
    return await openUpscalerLibrary(user);
  }
  const ticked = [...cleanUpGroup().querySelectorAll<HTMLInputElement>('input:checked')];
  const name = ticked.at(-1)?.closest('label')?.textContent?.trim();
  if (!name) throw new Error('No selected fix for the restore model');
  const options = await openFixOptions(user, name);
  await user.click(within(options).getByRole('button', { name: LIBRARY_LINK }));
  return await screen.findByRole('dialog', { name: 'Model library' });
}

/** Picks Kandinsky ImageSR 2.0 Q8 from either Upscale's model picker or Same size's restore library. */
export async function pickKandinskyQ8(user: User): Promise<void> {
  const library = screen.queryByRole('button', { name: /^Upscale model/ })
    ? await openUpscalerLibrary(user)
    : await openRestoreLibrary(user);
  await user.click(
    within(library).getByRole('button', { name: /^Kandinsky ImageSR 2\.0(?! Flash)/ }),
  );
  await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
}

/** Full `→`-joined plan line exposed as the `title` of the foot's Advanced settings button. */
export function footPlanTitle(): string | null {
  return document.querySelector('.foot-plan')?.getAttribute('title') ?? null;
}

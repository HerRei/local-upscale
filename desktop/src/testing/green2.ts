import { screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { expect } from 'vitest';

type User = ReturnType<typeof userEvent.setup>;

const PREVIEW_NAME = /^Preview( on)?$/;

/** The status bar's Preview button: it reads `Preview`, and `Preview on` while a preview shows. */
export function green2PreviewButton(): HTMLButtonElement {
  return screen.getByRole('button', { name: PREVIEW_NAME }) as HTMLButtonElement;
}

export function queryGreen2PreviewButton(): HTMLButtonElement | null {
  return screen.queryByRole('button', { name: PREVIEW_NAME }) as HTMLButtonElement | null;
}

/** Open the photo's square preview from the status bar. */
export async function openGreen2PatchPreview(user: User, refreshed: () => unknown): Promise<void> {
  await user.click(screen.getByRole('button', { name: 'Preview' }));
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'Preview on' }).getAttribute('aria-pressed')).toBe(
      'true',
    ),
  );
  await waitFor(refreshed);
  await new Promise((resolve) => setTimeout(resolve, 20));
}

/** Opens the tray under a ticked row by its value button and returns the tray. */
export async function openGreen2FixTray(user: User, name: string): Promise<HTMLElement> {
  const row = screen.getByRole('checkbox', { name }).closest('.fix-row') as HTMLElement;
  const value = row.querySelector('button.fix-value') as HTMLButtonElement;
  if (value.getAttribute('aria-expanded') !== 'true') await user.click(value);
  return screen.getByRole('group', { name: `${name} options` });
}

/** Opens the Model library from a ticked fix row's popover. */
export async function openGreen2FixLibrary(user: User, name: string): Promise<HTMLElement> {
  const tray = await openGreen2FixTray(user, name);
  await user.click(
    within(tray).getByRole('button', { name: /^(All \d+ models|Open in (?:the )?library)…$/ }),
  );
  return await screen.findByRole('dialog', { name: 'Model library' });
}

/** The Upscale section of the Enhance panel. */
export function green2Upscale(): HTMLElement {
  return screen.getByRole('region', { name: 'Upscale' });
}

/** The Content menu button of the Upscale section. */
export function green2Content(): HTMLButtonElement {
  return screen.getByRole('button', { name: /^Content,/ }) as HTMLButtonElement;
}

/** Chooses a Content value from its menu. */
export async function chooseGreen2Content(user: User, name: RegExp | string): Promise<void> {
  await user.click(green2Content());
  const menu = screen.getByRole('menu', { name: 'Content' });
  await user.click(within(menu).getByRole('menuitemradio', { name }));
}

/** The values the Content menu lists, read with the menu open; it is closed again after. */
export async function green2ContentNames(user: User): Promise<string[]> {
  await user.click(green2Content());
  const names = within(screen.getByRole('menu', { name: 'Content' }))
    .getAllByRole('menuitemradio')
    .map(
      (item) => item.querySelector('.picker-name')?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    );
  await user.keyboard('{Escape}');
  return names;
}

/**
 * The line under Quick and Best that counts the models chosen by hand (`1 custom`, `Custom model`)
 * with its Reset; null while it is empty.
 */
export function green2CustomLine(): HTMLElement | null {
  const line = document.querySelector('.preset-meta-copy') as HTMLElement | null;
  return line && line.textContent?.trim() ? line : null;
}

/** The model name of the Upscale section's Model row. */
export function green2UpscalerName(): HTMLElement | null {
  return document.querySelector('.upscale-model-name') as HTMLElement | null;
}

/** Opens the Model library from the Upscale section's model picker. */
export async function openGreen2UpscalerLibrary(user: User): Promise<HTMLElement> {
  await user.click(await within(green2Upscale()).findByRole('button', { name: /^Upscale model/ }));
  await user.click(
    within(screen.getByRole('group', { name: 'Upscale model options' })).getByRole('button', {
      name: /^All \d+ models…$/,
    }),
  );
  return await screen.findByRole('dialog', { name: 'Model library' });
}

/** Picks a library row and presses `Use for this job`. */
export async function useGreen2Upscaler(user: User, rowName: RegExp): Promise<void> {
  const library = await openGreen2UpscalerLibrary(user);
  await user.click(within(library).getByRole('button', { name: rowName }));
  await user.click(within(library).getByRole('button', { name: 'Use for this job' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
}

/** Tries HAT-S ×4 on the open square from the library and returns the preview square controls pill. */
export async function tryGreen2Candidate(user: User): Promise<HTMLElement> {
  const library = await openGreen2UpscalerLibrary(user);
  await user.click(within(library).getByRole('button', { name: /^HAT-S ×4/ }));
  await user.click(within(library).getByRole('button', { name: 'Try on this photo' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Model library' })).toBeNull());
  await screen.findByRole('radiogroup', { name: 'Compare models' });
  return screen.getByRole('group', { name: 'Preview square controls' });
}

/** Opens the Advanced settings sheet from the panel foot and returns it. */
export async function openGreen2Advanced(user: User): Promise<HTMLElement> {
  const trigger = document.querySelector('.foot-plan') as HTMLButtonElement;
  if (trigger.getAttribute('aria-expanded') !== 'true') await user.click(trigger);
  return screen.getByRole('group', { name: 'Advanced settings' });
}

/** The plan line: the steps in run order, which the foot's Advanced settings line holds as its title. */
export function green2PlanLine(): string {
  return document.querySelector('.foot-plan')?.getAttribute('title') ?? '';
}

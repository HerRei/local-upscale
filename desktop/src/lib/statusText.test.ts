import { expect, it } from 'vitest';
import { resultKindMatchesTask } from './statusText';

it('matches image restore and upscale together and keeps edit and video separate', () => {
  expect(resultKindMatchesTask('restore', 'upscale')).toBe(true);
  expect(resultKindMatchesTask('upscale', 'denoise')).toBe(true);
  expect(resultKindMatchesTask('edit', 'edit')).toBe(true);
  expect(resultKindMatchesTask('video', 'video')).toBe(true);
  expect(resultKindMatchesTask('upscale', 'edit')).toBe(false);
  expect(resultKindMatchesTask('restore', 'video')).toBe(false);
  expect(resultKindMatchesTask('edit', 'upscale')).toBe(false);
  expect(resultKindMatchesTask(undefined, 'edit')).toBe(true);
  expect(resultKindMatchesTask('unknown', '')).toBe(true);
});

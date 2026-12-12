import { expect, test } from '@playwright/test';
import { openApp, showPane } from './app';
import { kandinsky, ready } from './fixtures';

const photo = { ...kandinsky, settings: { ...ready.settings, output_scale: 4 } };
const video = {
  photos: 0,
  video: true,
  worker: 'ready' as const,
  features: ['image_multi_fix', 'video_interpolation'],
  videoEngines: ['spandrel_image', 'seedvr2', 'flashvsr'],
  installed: ['span_photo_x4', 'flashvsr_v11'],
  settings: {
    task: 'video',
    video_task: 'upscale',
    quality: 'quick',
    selected_video_model_id: 'frame_by_frame',
    selected_model_id: 'span_photo_x4',
    output_scale: 4,
  },
};

test('photo Method offers Faithful and Redraw and selects the same models', async ({ page }) => {
  await openApp(page, photo);
  await showPane(page, 'enhance');
  const method = page.getByRole('radiogroup', { name: 'Method' });
  await expect(method.getByRole('radio')).toHaveText(['Faithful', 'Redraw']);
  await expect(method.getByRole('radio', { name: 'Faithful' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await method.getByRole('radio', { name: 'Redraw' }).click();
  await expect(method.getByRole('radio', { name: 'Redraw' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(page.locator('.upscale-model-name-text')).toHaveText('Kandinsky ImageSR 2.0 Q8');
  await method.getByRole('radio', { name: 'Faithful' }).click();
  await expect(page.locator('.upscale-model-name-text')).toHaveText('LocalSR Photo M');
});

test('video Method offers Per frame and Redraw and selects the same models', async ({ page }) => {
  await openApp(page, video);
  await showPane(page, 'enhance');
  const method = page.getByRole('radiogroup', { name: 'Method' });
  await expect(method.getByRole('radio')).toHaveText(['Per frame', 'Redraw']);
  await expect(method.getByRole('radio', { name: 'Per frame' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await method.getByRole('radio', { name: 'Redraw' }).click();
  await expect(method.getByRole('radio', { name: 'Redraw' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await expect(page.locator('.upscale-model-name-text')).toHaveText(/FlashVSR/);
  await method.getByRole('radio', { name: 'Per frame' }).click();
  await expect(page.locator('.upscale-model-name-text')).toHaveText('LocalSR Photo S');
});

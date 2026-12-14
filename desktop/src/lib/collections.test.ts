import { expect, it } from 'vitest';
import { sameFields, withSelected } from './collections';
import type { MediaItem } from './types';

it('compares own enumerable fields by identity, including keys with undefined values', () => {
  const entries = ['photo'];
  expect(sameFields({ entries, ready: undefined }, { ready: undefined, entries })).toBe(true);
  expect(sameFields({ entries }, { entries: ['photo'] })).toBe(false);
  expect(sameFields({ ready: undefined }, { other: undefined })).toBe(false);
});

it('reuses an unchanged selection and keeps unaffected rows by identity', () => {
  const photo: MediaItem = {
    id: 'photo',
    path: '/photo.png',
    name: 'photo.png',
    kind: 'image',
    width: 5000,
    height: 1000,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: false,
  };
  const selected = { ...photo, id: 'selected', selected: true };
  const other = { ...photo, id: 'other' };
  const media = [photo, selected, other];

  expect(withSelected(media, 'selected')).toBe(media);
  const next = withSelected(media, 'photo');
  expect(next).toEqual([{ ...photo, selected: true }, { ...selected, selected: false }, other]);
  expect(next[2]).toBe(other);
  expect(selected.selected).toBe(true);

  const cleared = withSelected(media, undefined);
  expect(cleared.map(({ selected }) => selected)).toEqual([false, false, false]);
  expect(cleared[0]).toBe(photo);
});

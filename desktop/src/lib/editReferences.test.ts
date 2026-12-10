import { describe, expect, it } from 'vitest';
import {
  overLimit,
  referenceBlockReason,
  referenceLimit,
  referenceNote,
  referenceToolTip,
} from './editReferences';
import type { EditModel, EditReference } from './types';

const ref = (id: string, status: EditReference['status'] = 'ready'): EditReference => ({
  id,
  name: `${id}.jpg`,
  width: 800,
  height: 600,
  preview_data_url: '',
  status,
  error: status === 'failed' ? 'Bad image' : '',
});

const qwen = {
  model_id: 'qwen_edit_2511_q2_k',
  name: 'Qwen Image Edit 2511 · Q2_K',
  family: 'qwen-image-edit-2511',
  max_references: 2,
} as EditModel;

const flux = {
  model_id: 'flux2_klein_4b_q4_0',
  name: 'FLUX.2 klein 4B · Q4_0',
  family: 'flux2-klein-4b',
  max_references: 3,
} as EditModel;

const mage = {
  model_id: 'mage_flow_edit_turbo_q6_k',
  name: 'Mage-Flow-Edit-Turbo · Q6_K',
  family: 'mage-flow-edit-turbo',
  max_references: 0,
} as EditModel;

describe('editReferences', () => {
  it('reads reference limits per model and returns 0 for custom models', () => {
    expect(referenceLimit(undefined)).toBe(0);
    expect(referenceLimit(mage)).toBe(0);
    expect(referenceLimit(qwen)).toBe(2);
    expect(referenceLimit(flux)).toBe(3);
    expect(referenceLimit({ model_id: '__custom__', max_references: 2 })).toBe(0);
  });

  it('computes overLimit and singular/plural notes across limits 0, 1, 2, 3 with 0 to 4 refs', () => {
    const refs = [ref('a'), ref('b'), ref('c'), ref('d')];

    expect(overLimit(refs, 0).map((r) => r.id)).toEqual(['a', 'b', 'c', 'd']);
    expect(referenceNote(refs.slice(0, 1), 0)).toEqual({
      text: 'This model takes no references.',
      action: 'Remove them',
      ids: ['a'],
    });
    expect(referenceBlockReason(refs.slice(0, 1), 0)).toBe(
      'This model takes no references. Remove them first.',
    );

    expect(overLimit(refs.slice(0, 2), 1).map((r) => r.id)).toEqual(['b']);
    expect(referenceNote(refs.slice(0, 2), 1)).toEqual({
      text: 'This model takes 1 reference.',
      action: 'Remove image 3',
      ids: ['b'],
    });
    expect(referenceBlockReason(refs.slice(0, 2), 1)).toBe(
      'This model takes 1 reference. Remove one first.',
    );

    expect(overLimit(refs.slice(0, 3), 2).map((r) => r.id)).toEqual(['c']);
    expect(referenceNote(refs.slice(0, 3), 2)).toEqual({
      text: 'This model takes 2 references.',
      action: 'Remove image 4',
      ids: ['c'],
    });

    expect(overLimit(refs, 2).map((r) => r.id)).toEqual(['c', 'd']);
    expect(referenceNote(refs, 2)).toEqual({
      text: 'This model takes 2 references.',
      action: 'Remove the extra 2',
      ids: ['c', 'd'],
    });

    expect(overLimit(refs.slice(0, 3), 3)).toEqual([]);
    expect(referenceNote(refs.slice(0, 3), 3)).toBeNull();
    expect(referenceBlockReason(refs.slice(0, 3), 3)).toBe('');
  });

  it('reports pending and failed reference block reasons and tooltips', () => {
    expect(referenceNote([ref('a', 'ready'), ref('b', 'failed')], 2)).toEqual({
      text: 'Image 3 could not be read.',
      action: 'Remove it',
      ids: ['b'],
    });
    expect(referenceBlockReason([ref('a', 'ready'), ref('b', 'failed')], 2)).toBe(
      'Image 3 could not be read. Remove it first.',
    );
    expect(referenceBlockReason([ref('a', 'pending')], 2)).toBe('A reference is still loading.');

    expect(referenceToolTip(qwen, [ref('a')], 2)).toBe('Add a reference image');
    expect(referenceToolTip(qwen, [ref('a'), ref('b')], 2)).toBe(
      'Qwen Image Edit 2511 takes 2 references.',
    );
    expect(referenceToolTip({ ...qwen, name: 'Model · Q4' }, [ref('a')], 1)).toBe(
      'Qwen Image Edit 2511 takes 1 reference.',
    );
    expect(referenceToolTip(mage, [], 0)).toBe('Mage-Flow-Edit-Turbo takes no reference images.');
    expect(
      referenceToolTip(
        { model_id: '__custom__', name: 'Your edit model', family: 'flux2-klein' },
        [],
        0,
      ),
    ).toBe('Your own model takes no reference images.');
  });
});

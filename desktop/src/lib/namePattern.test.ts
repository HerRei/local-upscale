import { describe, expect, it } from 'vitest';

import { insertPart, removePart, usedParts } from './namePattern';

describe('usedParts', () => {
  it('lists known parts and ignores unknown braces', () => {
    expect([...usedParts('{name}_{scale}_{model}_{date}')]).toEqual([
      'name',
      'scale',
      'model',
      'date',
    ]);
    expect([...usedParts('{name}_{feature}_{unknown}_{seed}')]).toEqual(['name', 'seed']);
    expect([...usedParts('plain_text')]).toEqual([]);
  });
});

describe('insertPart', () => {
  it('inserts at the start without a leading separator', () => {
    expect(insertPart('', 'name', 0)).toEqual({ value: '{name}', caret: 6 });
    expect(insertPart('{task}', 'name', 0)).toEqual({ value: '{name}_{task}', caret: 6 });
  });

  it('inserts after a part with a leading underscore', () => {
    expect(insertPart('{name}', 'task', 6)).toEqual({ value: '{name}_{task}', caret: 13 });
  });

  it('inserts after a separator without doubling it', () => {
    expect(insertPart('{name}_', 'task', 7)).toEqual({ value: '{name}_{task}', caret: 13 });
    expect(insertPart('{name}-', 'task', 7)).toEqual({ value: '{name}-{task}', caret: 13 });
    expect(insertPart('{name} ', 'task', 7)).toEqual({ value: '{name} {task}', caret: 13 });
    expect(insertPart('{name}.', 'task', 7)).toEqual({ value: '{name}.{task}', caret: 13 });
  });

  it('inserts in the middle and places the caret after the new part', () => {
    expect(insertPart('{name}_{date}', 'scale', 6)).toEqual({
      value: '{name}_{scale}_{date}',
      caret: 14,
    });
    expect(insertPart('{name}_{date}', 'scale', 7)).toEqual({
      value: '{name}_{scale}_{date}',
      caret: 14,
    });
    expect(insertPart('{name}{date}', 'scale', 6)).toEqual({
      value: '{name}_{scale}_{date}',
      caret: 14,
    });
  });
});

describe('removePart', () => {
  it('takes the part and one separator next to it', () => {
    expect(removePart('{name}_{task}_{scale}', 'task')).toBe('{name}_{scale}');
    expect(removePart('{name}_{task}', 'task')).toBe('{name}');
    expect(removePart('{name}_{task}', 'name')).toBe('{task}');
    expect(removePart('{name}__{task}', 'task')).toBe('{name}_');
    expect(removePart('{name}-{scale}', 'scale')).toBe('{name}');
    expect(removePart('{name} {scale}', 'scale')).toBe('{name}');
    expect(removePart('{name}.{scale}', 'scale')).toBe('{name}');
  });
});

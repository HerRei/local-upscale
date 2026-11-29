// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { insertPrompt } from './promptExamples';

describe('insertPrompt', () => {
  const field = (value: string): HTMLTextAreaElement => {
    const textarea = document.createElement('textarea');
    textarea.value = value;
    document.body.append(textarea);
    return textarea;
  };

  it('selects the [slot] of an example', () => {
    const textarea = field('');
    const result = insertPrompt(textarea, 'Remove [the person on the left] from the photo.');
    expect(textarea.value).toBe('Remove the person on the left from the photo.');
    expect([textarea.selectionStart, textarea.selectionEnd]).toEqual([7, 29]);
    expect(result.slot).toEqual([7, 29]);
  });

  it('takes a recipe instruction literally with slots off: the brackets stay, nothing is selected', () => {
    const textarea = field('My own words');
    const text = 'Remove [the person] and keep the rest.';
    const result = insertPrompt(textarea, text, { slots: false });
    expect(textarea.value).toBe(text);
    expect(result.slot).toBeNull();
    expect([textarea.selectionStart, textarea.selectionEnd]).toEqual([text.length, text.length]);
  });
});

import { describe, expect, it } from 'vitest';
import {
  answerTextSearch,
  emptyTextLines,
  failTextSearch,
  keptTextLines,
  linePath,
  linesText,
  startTextSearch,
  textSearchState,
} from './textLines';

const RESULT_A = {
  lines: [
    [10, 20, 90, 20, 90, 38, 10, 38],
    [12, 50, 80, 50, 80, 68, 12, 68],
  ],
  width: 200,
  height: 150,
};

describe('textLines', () => {
  it('12 lines, 1 line, No text found', () => {
    expect(linesText(12)).toBe('12 lines');
    expect(linesText(1)).toBe('1 line');
    expect(linesText(0)).toBe('No text found');
  });

  it('Stopped. returns to idle without an error', () => {
    let store = emptyTextLines();
    store = startTextSearch(store, 'm1', 0.5);
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'searching' });

    store = failTextSearch(store, 'm1', 0.5, 'Stopped.');
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'idle' });

    store = startTextSearch(store, 'm1', 0.5);
    store = failTextSearch(store, 'm1', 0.5, 'The text detector could not be installed.');
    expect(textSearchState(store, 'm1', 0.5)).toEqual({
      status: 'failed',
      message: 'The text detector could not be installed.',
    });
  });

  it('an answer for another photo does not change the selected one', () => {
    let store = emptyTextLines();
    store = startTextSearch(store, 'm1', 0.5);
    store = answerTextSearch(store, 'm2', 0.5, RESULT_A);
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'searching' });
    expect(textSearchState(store, 'm2', 0.5)).toEqual({ status: 'found', result: RESULT_A });
  });

  it('a kept answer is found without a new request', () => {
    let store = emptyTextLines();
    store = answerTextSearch(store, 'm1', 0.5, RESULT_A);
    expect(keptTextLines(store, 'm1', 0.5)).toEqual(RESULT_A);
    expect(keptTextLines(store, 'm1', 0.75)).toBeUndefined();
    store = startTextSearch(store, 'm1', 0.5);
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'found', result: RESULT_A });
  });

  it('the outline closes on its first corner', () => {
    expect(linePath([10, 20, 90, 20, 90, 38, 10, 38])).toBe('M10 20 L90 20 90 38 10 38 Z');
    expect(linePath([10, 20])).toBe('');
  });
});

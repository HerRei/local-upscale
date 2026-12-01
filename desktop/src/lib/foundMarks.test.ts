import { describe, expect, it } from 'vitest';
import {
  answerSearch,
  countText,
  DEFAULT_SENSITIVITY,
  failSearch,
  idleSearches,
  markCentre,
  nextMark,
  searchOf,
  SENSITIVITY_STOPS,
  startSearch,
  stoppedSearch,
  triggerText,
} from './foundMarks';
import type { FoundSummary } from './types';

const summary = (count: number, many = false): FoundSummary => ({
  count,
  marks: [],
  seconds: 1.5,
  rev: 3,
  marks_per_megapixel: many ? 40 : 0.2,
  many,
});

describe('the sensitivity stops', () => {
  it('are 0.15, 0.35 and 0.6 and Normal is the default', () => {
    expect(SENSITIVITY_STOPS.map((stop) => [stop.label, stop.value])).toEqual([
      ['Careful', 0.15],
      ['Normal', 0.35],
      ['Thorough', 0.6],
    ]);
    expect(SENSITIVITY_STOPS.map((stop) => stop.title)).toEqual([
      'Only clear marks',
      'The usual setting',
      'Fainter marks too; check fine detail',
    ]);
    expect(DEFAULT_SENSITIVITY).toBe(0.35);
    expect(SENSITIVITY_STOPS.find((stop) => stop.value === DEFAULT_SENSITIVITY)?.label).toBe(
      'Normal',
    );
  });
});

describe('a search per photo', () => {
  it('starts idle', () => {
    expect(searchOf(idleSearches(), 'a')).toEqual({ status: 'idle', many: false, message: '' });
  });

  it('start marks the photo as searching and nothing else', () => {
    const state = startSearch(idleSearches(), 'a');
    expect(searchOf(state, 'a').status).toBe('searching');
    expect(searchOf(state, 'b').status).toBe('idle');
  });

  it('an answer ends the search and keeps many for the photo', () => {
    let state = startSearch(idleSearches(), 'a');
    state = answerSearch(state, 'a', summary(312, true));
    expect(searchOf(state, 'a')).toEqual({ status: 'idle', many: true, message: '' });
    // Finding again with fewer marks takes the warning away.
    state = answerSearch(startSearch(state, 'a'), 'a', summary(5, false));
    expect(searchOf(state, 'a').many).toBe(false);
  });

  it('many is kept per photo', () => {
    let state = answerSearch(startSearch(idleSearches(), 'a'), 'a', summary(312, true));
    state = answerSearch(startSearch(state, 'b'), 'b', summary(4, false));
    expect(searchOf(state, 'a').many).toBe(true);
    expect(searchOf(state, 'b').many).toBe(false);
  });

  it('an answer for another photo does not change the selected one', () => {
    const selected = answerSearch(startSearch(idleSearches(), 'a'), 'a', summary(312, true));
    const later = answerSearch(startSearch(selected, 'b'), 'b', summary(9, true));
    expect(searchOf(later, 'a')).toEqual(searchOf(selected, 'a'));
    expect(searchOf(later, 'b').status).toBe('idle');
  });

  it('Stopped. returns to idle without an error, keeping what was known', () => {
    let state = answerSearch(startSearch(idleSearches(), 'a'), 'a', summary(312, true));
    state = failSearch(startSearch(state, 'a'), 'a', 'Stopped.');
    expect(searchOf(state, 'a')).toEqual({ status: 'idle', many: true, message: '' });
    expect(stoppedSearch(startSearch(state, 'a'), 'a')).toEqual(state);
  });

  it('another failure keeps its message, and a new search clears it', () => {
    let state = failSearch(
      startSearch(idleSearches(), 'a'),
      'a',
      'Marks can be changed when the queue is done.',
    );
    expect(searchOf(state, 'a')).toEqual({
      status: 'failed',
      many: false,
      message: 'Marks can be changed when the queue is done.',
    });
    state = startSearch(state, 'a');
    expect(searchOf(state, 'a')).toMatchObject({ status: 'searching', message: '' });
  });
});

describe('the words', () => {
  it('the trigger reads Find…, 312 found, 1 found, Looking…', () => {
    expect(triggerText(0, false)).toBe('Find…');
    expect(triggerText(312, false)).toBe('312 found');
    expect(triggerText(1, false)).toBe('1 found');
    expect(triggerText(312, true)).toBe('Looking…');
    expect(triggerText(0, true)).toBe('Looking…');
  });

  it('the count reads 312 found · 3 painted by you, 1 found, None found', () => {
    expect(countText(312, 3)).toBe('312 found · 3 painted by you');
    expect(countText(312, 0)).toBe('312 found');
    expect(countText(1, 0)).toBe('1 found');
    expect(countText(0, 0)).toBe('None found');
    expect(countText(0, 2)).toBe('None found · 2 painted by you');
  });
});

describe('the next mark', () => {
  const marks: FoundSummary['marks'] = [
    [10, 10, 20, 20, 0, 100],
    [50, 100, 70, 130, 1, 600],
    [5, 400, 15, 410, 0, 100],
  ];

  it('goes from the first mark to the next, top to bottom, and wraps', () => {
    expect(nextMark(marks, null, 1)).toBe(0);
    expect(nextMark(marks, 0, 1)).toBe(1);
    expect(nextMark(marks, 2, 1)).toBe(0);
  });

  it('goes back with the other direction, and starts at the last one', () => {
    expect(nextMark(marks, 1, -1)).toBe(0);
    expect(nextMark(marks, 0, -1)).toBe(2);
    expect(nextMark(marks, null, -1)).toBe(2);
  });

  it('has none without marks, and holds on a list that shrank', () => {
    expect(nextMark([], null, 1)).toBeNull();
    expect(nextMark(marks, 9, 1)).toBe(0);
  });

  it('centres on the middle of the box', () => {
    expect(markCentre(marks[1])).toEqual({ x: 60, y: 115 });
  });
});

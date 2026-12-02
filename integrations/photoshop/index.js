'use strict';
// The panel. Decisions are made in lib/; this file only reads the controls and shows text.

const photoshop = require('photoshop');
const uxp = require('uxp');
const os = require('os');
const nodeFs = require('fs');

const { createAdapter } = require('./lib/ps_adapter');
const { enhanceDocument } = require('./lib/session');
const { recipeNames, choiceList } = require('./lib/recipes');

const adapter = createAdapter({ photoshop, uxp, os, fs: nodeFs });
const $ = (id) => document.getElementById(id);

let choices = choiceList([]);
let stopRequested = false;
let running = false;

function remember(key, value) {
  try {
    localStorage.setItem(`localsr.${key}`, value);
  } catch {
    // Storage may be unavailable; the panel works without it.
  }
}

function recall(key) {
  try {
    return localStorage.getItem(`localsr.${key}`);
  } catch {
    return null;
  }
}

async function loadChoices() {
  const text = await adapter.readSettingsText();
  choices = choiceList(text ? recipeNames(text) : []);
  const select = $('choice');
  select.innerHTML = '';
  for (const choice of choices) {
    const option = document.createElement('option');
    option.value = choice.id;
    option.textContent = choice.label;
    select.appendChild(option);
  }
  const saved = recall('choice');
  if (saved && choices.some((choice) => choice.id === saved)) select.value = saved;
  const placement = recall('placement');
  if (placement) $('placement').value = placement;
}

function currentChoice() {
  const typed = $('recipe-name').value.trim();
  if (typed) return { kind: 'recipe', value: typed };
  return choices.find((choice) => choice.id === $('choice').value) || choices[0];
}

function show(text, percent) {
  $('status').textContent = text;
  if (typeof percent === 'number') $('bar').value = percent;
}

function showProblems(list) {
  const target = $('problems');
  target.innerHTML = '';
  for (const problem of list) {
    const item = document.createElement('li');
    item.textContent = problem.message;
    target.appendChild(item);
  }
}

async function start() {
  if (running) return;
  if (!adapter.hasDocument()) {
    show('Open a document first.', 0);
    return;
  }
  running = true;
  stopRequested = false;
  $('start').disabled = true;
  $('stop').disabled = false;
  showProblems([]);
  remember('choice', $('choice').value);
  remember('placement', $('placement').value);
  try {
    const result = await enhanceDocument(adapter, {
      choice: currentChoice(),
      placement: $('placement').value,
      status: show,
      isCancelled: () => stopRequested,
    });
    show(result.message, result.outcome === 'finished' && result.opened.length > 0 ? 100 : 0);
    showProblems(result.problems);
  } catch (error) {
    show(`Something went wrong: ${(error && error.message) || error}`, 0);
  } finally {
    running = false;
    $('start').disabled = false;
    $('stop').disabled = true;
  }
}

$('start').addEventListener('click', () => void start());
$('stop').addEventListener('click', () => {
  stopRequested = true;
});

loadChoices().catch(() => show('Could not read LocalSR’s recipes; the presets still work.', 0));

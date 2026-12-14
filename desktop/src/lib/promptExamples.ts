export type PromptCategory = 'reference' | 'restore' | 'light' | 'scene' | 'subject';

export const PROMPT_CATEGORIES: { id: PromptCategory; label: string }[] = [
  { id: 'restore', label: 'Restore' },
  { id: 'light', label: 'Light' },
  { id: 'scene', label: 'Scene' },
  { id: 'subject', label: 'Subject' },
  { id: 'reference', label: 'Reference' },
];

export interface PromptExample {
  title: string;
  category: PromptCategory;
  prompt: string;
  /** Shown under the prompt; the Colour entry points to the Fix that only adds colour. */
  note?: string;
  /** Edit model families this prompt is shown for; list-wide families apply when absent. */
  families?: string[];
}

export const PROMPT_EXAMPLES: PromptExample[] = [
  {
    title: 'Scratches & dust',
    category: 'restore',
    prompt:
      'Remove the scratches, dust specks and stains. Keep the faces, the grain and everything else unchanged.',
  },
  {
    title: 'Remove object',
    category: 'restore',
    prompt:
      'Remove [the person on the left] and fill the gap with what is behind. Keep everyone and everything else unchanged.',
  },
  {
    title: 'Remove glare',
    category: 'restore',
    prompt:
      'Remove glare and reflections from [the glasses]. Keep the eyes, skin texture and lighting unchanged.',
  },
  {
    title: 'Colourise B&W',
    category: 'light',
    prompt:
      'Add natural colour to this black-and-white photo. Keep the faces, the lighting and every detail unchanged.',
    note: 'Repaints the photo. To only add colour, use Fix › Colour.',
  },
  {
    title: 'Golden hour',
    category: 'light',
    prompt:
      'Shift the lighting to warm late-afternoon golden-hour sun. Keep the subject, clothing and framing unchanged.',
  },
  {
    title: 'Soften shadows',
    category: 'light',
    prompt:
      'Soften the harsh shadows on [the face] while keeping natural contrast and skin texture.',
  },
  {
    title: 'Film look',
    category: 'light',
    prompt:
      'Give the photo a subtle colour-film look: a little warmer, softer contrast and fine grain. Keep the subject and framing unchanged.',
  },
  {
    title: 'Replace background',
    category: 'scene',
    prompt:
      'Replace the background with [a plain light grey wall]. Keep the person, their clothing and the light on them unchanged.',
  },
  {
    title: 'Portrait blur',
    category: 'scene',
    prompt:
      'Softly blur the background like a wide-aperture portrait lens. Keep the subject sharp and unchanged.',
  },
  {
    title: 'Replace sky',
    category: 'scene',
    prompt:
      'Replace the sky with [a clear blue sky with soft white clouds]. Match the ambient light on the foreground.',
  },
  {
    title: 'Season shift',
    category: 'scene',
    prompt:
      'Change the surroundings to [early autumn foliage]. Keep the people, buildings and framing unchanged.',
  },
  {
    title: 'Change clothing',
    category: 'subject',
    prompt:
      'Change [the jacket] to [a dark navy wool coat]. Keep the face, pose and lighting unchanged.',
  },
  {
    title: 'Natural smile',
    category: 'subject',
    prompt:
      'Give [the person on the left] a relaxed, natural smile. Keep their identity, pose and lighting unchanged.',
  },
  {
    title: 'Product studio shot',
    category: 'subject',
    prompt:
      'Place [the product] on a clean matte surface with soft studio lighting and gentle shadow. Keep labels and text exact.',
  },
  {
    title: 'Sky from image 2',
    category: 'reference',
    prompt:
      'Replace the sky with the sky from image 2. Keep everything below the horizon unchanged.',
  },
  {
    title: 'Wear it',
    category: 'reference',
    prompt:
      'Dress [the person] in [the jacket] from image 2. Keep the face, the pose and the background unchanged.',
  },
  {
    title: 'Place an object',
    category: 'reference',
    prompt:
      'Put [the lamp] from image 2 on [the table]. Match the light and the shadows of the photo.',
  },
  {
    title: 'Borrow the look',
    category: 'reference',
    prompt:
      'Give the photo the colours and the mood of image 2. Keep what is in the photo unchanged.',
  },
];

export const PROMPT_EXAMPLE_FAMILIES: string[] = [
  'flux2-klein-4b',
  'flux2-klein',
  'flux-3-image-klein',
  'flux3-klein',
  'qwen-image-edit-2511',
  'mage-flow-edit-turbo',
  'kandinsky-5-i2i-lite',
];

export function examplesFor(family: string | undefined, includeReferences = true): PromptExample[] {
  if (!family) return [];
  return PROMPT_EXAMPLES.filter(
    (example) =>
      (includeReferences || example.category !== 'reference') &&
      (example.families ?? PROMPT_EXAMPLE_FAMILIES).includes(family),
  );
}

export interface InsertedPrompt {
  text: string;
  slot: [number, number] | null;
  /** False when the browser's own editing refused and the value was set directly. */
  undoable: boolean;
}

/** The text without its brackets and the first slot span, if any. */
export function splitSlot(prompt: string): { text: string; slot: [number, number] | null } {
  const match = /\[([^\]]*)\]/.exec(prompt);
  if (!match) return { text: prompt, slot: null };
  const start = match.index;
  const text = prompt.replace(/\[([^\]]*)\]/g, '$1');
  return { text, slot: [start, start + match[1].length] };
}

/**
 * Replaces the field's whole text through its own editing, so the WebView's undo holds the old
 * text, and selects the [slot] words. With `slots: false` the text is taken literally (a recipe's
 * instruction, in which a `[word]` the user typed is not a slot) and the caret goes to its end.
 */
export function insertPrompt(
  textarea: HTMLTextAreaElement,
  prompt: string,
  { slots = true }: { slots?: boolean } = {},
): InsertedPrompt {
  const { text, slot } = slots ? splitSlot(prompt) : { text: prompt, slot: null };
  textarea.focus();
  textarea.select();
  let undoable = false;
  try {
    undoable =
      typeof document.execCommand === 'function' && document.execCommand('insertText', false, text);
  } catch {
    undoable = false;
  }
  if (!undoable) {
    textarea.value = text;
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }
  if (slot) textarea.setSelectionRange(slot[0], slot[1]);
  else textarea.setSelectionRange(text.length, text.length);
  return { text, slot, undoable };
}

/**
 * Where the browser's own editing refused (`insertPrompt` returned `undoable: false`), the
 * WebView has no undo step for the replaced text; this one ⌘Z or Ctrl+Z gives it back.
 */
export function keepForUndo(field: HTMLTextAreaElement, old: string): void {
  const restore = (event: KeyboardEvent): void => {
    if (['Control', 'Meta', 'Shift', 'Alt'].includes(event.key)) return;
    const isUndo = (event.metaKey || event.ctrlKey) && !event.shiftKey && event.key === 'z';
    if (isUndo) {
      event.preventDefault();
      field.value = old;
      field.dispatchEvent(new Event('input', { bubbles: true }));
    }
    field.removeEventListener('keydown', restore);
  };
  field.addEventListener('keydown', restore);
}

export function isExampleText(value: string): boolean {
  return PROMPT_EXAMPLES.some((example) => splitSlot(example.prompt).text === value);
}

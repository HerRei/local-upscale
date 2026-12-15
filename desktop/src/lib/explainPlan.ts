import { formatBytes } from './format';
import { strengthLabel } from './fixRows';
import { timeText } from './timeText';
import { STEPS } from './steps';
import type { AutopilotAlternative, AutopilotExplainItem, AutopilotPlan } from './types';

const cap = (s: string) => (s ? s[0].toUpperCase() + s.slice(1).replaceAll('_', ' ') : '');
const duration = (seconds: number) => timeText(seconds).text;
const label = (element: string) => {
  const key = element.split(':').pop() ?? element;
  if (key === 'deflicker') return 'De-flicker';
  return STEPS.find((step) => step.id === key || step.fix_kind === key)?.label ?? cap(key);
};

export function explainPlan(plan: AutopilotPlan, modelName: (id: string) => string) {
  let rejectedCount = 0;
  return (plan.explain ?? []).flatMap((item: AutopilotExplainItem) => {
    if (item.action === 'keep' && item.because.every((reason) => reason.code === 'kept_setting'))
      return [];
    const reason = (code: string) => item.because.find((entry) => entry.code === code)?.args;
    const name = item.chosen ? modelName(item.chosen) : '';
    const found = reason('found');
    const strength = reason('strength');
    const sentences: string[] = [];
    const seen = reason('seen_kind');
    const size = reason('upscale_reason');
    const content = String(
      reason('content_fit')?.content ??
        plan.change?.content ??
        plan.explain?.find((entry) => entry.element === 'content')?.chosen ??
        '',
    );
    if (seen)
      sentences.push(
        `${cap(String(seen.kind))}: ${seen.sure ? 'it looks like' : 'most likely'} a ${String(seen.kind)}.`,
      );
    if (size) {
      const scale = plan.change?.output_scale ?? Number(item.chosen);
      if (size.reason === 'small' && size.width && size.height && scale > 0)
        sentences.push(`${scale}×: the photo is small, ${size.width} × ${size.height}.`);
      else if (String(size.reason).startsWith('already_upscaled'))
        sentences.push('Same size: this file looks enlarged already.');
      else if (size.reason === 'high_res' && size.megapixels)
        sentences.push(`Same size: ${size.megapixels} MP is already large.`);
    }
    if (reason('target_size_set')) sentences.push('Kept: you set the size.');
    if (reason('kept_setting') && item.element === 'content' && item.chosen)
      sentences.push(`${cap(item.chosen)}: kept as you set it.`);
    if (reason('same_size') && item.element === 'upscaler')
      sentences.push('Left off: Same size needs no upscaler.');
    if (item.element === 'upscaler' && name) {
      if (reason('pinned')) sentences.push(`${name}: you chose it for ${cap(plan.quality)}.`);
      else if (reason('quality_rank') && reason('fits'))
        sentences.push(
          `${name}: the best ${content ? `${content} ` : ''}model at ${cap(plan.quality)} that runs well here.`,
        );
      else if (reason('content_fit'))
        sentences.push(`${name}: made for ${String(reason('content_fit')?.content ?? content)}.`);
    }
    if (item.element.startsWith('fix:')) {
      const level = String(found?.level ?? '');
      const defect = String(found?.defect ?? item.element.split(':')[1]);
      if (item.action === 'skip') {
        if (reason('chance'))
          sentences.push(`Left off: ${level} ${defect}, and a fix was not likely enough to help.`);
        else if (reason('time') || reason('quick_time_gate')) {
          const seconds = Number((reason('time') ?? reason('quick_time_gate'))?.seconds);
          sentences.push(
            `Left off at Quick: ${seconds > 0 ? `it would add ${duration(seconds)}. ` : ''}Best would use it.`,
          );
        } else if (reason('not_measured'))
          sentences.push('Left off: no fix has been tested for this yet.');
        else if (reason('one_fix_only'))
          sentences.push(
            `Left off: one fix at a time, and ${label(String(reason('one_fix_only')?.other ?? 'another fix'))} helps more here.`,
          );
        else if (reason('film_grain_kept'))
          sentences.push('Left off: this is film grain, and it is kept.');
      } else if (found && name) {
        const at =
          strength && typeof strength.strength === 'number'
            ? ` at ${strengthLabel(strength.strength)}`
            : '';
        const places =
          found.places != null && found.of != null
            ? ` in ${found.places} of ${found.of} places`
            : '';
        sentences.push(`${name}${at}: ${level} ${defect}${places}.`);
      }
      const helped = reason('helped');
      if (helped && Number(helped.count) > 0) {
        const count = Number(helped.count);
        sentences.push(
          count < 20
            ? `It helped in ${Number(helped.helped_count ?? Math.round(Number(helped.chance) * count))} of ${count} test photos like this.`
            : `It helped in ${Math.round(Number(helped.chance) * 100)} % of test photos like this.`,
        );
      }
    }
    const faces = reason('faces_seen');
    if (faces && !reason('faces_sharp') && Number(faces.count) > 0)
      sentences.push(
        `${strength && typeof strength.strength === 'number' ? strengthLabel(strength.strength) + ': ' : ''}${Number(faces.count) === 1 ? '1 face' : `${faces.count} faces`}${faces.min_face_px ? `, ${Number(faces.count) === 1 ? '' : 'the smallest '}${faces.min_face_px} px` : ''}.`,
      );
    if (reason('faces_sharp'))
      sentences.push(
        `Left off: ${Number(reason('faces_sharp')?.count) === 1 ? 'the one face is' : 'the faces are'} large and sharp.`,
      );
    if (reason('lowlight_seen')) sentences.push('Low light was found.');
    if (reason('text_seen')) sentences.push('Text was found.');
    if (item.element === 'step:sharpen' && found)
      sentences.push('Softness or mild blur was found.');
    if (reason('scan_seen')) sentences.push('Interlaced scan was found.');
    if (reason('shake_seen')) sentences.push('Camera shake was found.');
    if (reason('flicker_seen')) sentences.push('Flicker was found.');
    if (item.action === 'skip' && reason('same_size') && item.element.startsWith('step:'))
      sentences.push('Left off: this step needs enlargement.');
    if (item.action === 'skip' && reason('media_kind'))
      sentences.push('Left off: this step is not available for this media.');
    if (item.action === 'skip' && reason('bit_depth'))
      sentences.push('Left off: this output bit depth cannot use de-flicker.');
    if (item.action === 'skip' && reason('no_model'))
      sentences.push('Left off: its model is not downloaded.');
    if (item.action === 'skip' && reason('faithful_upscaler'))
      sentences.push('Left off: this upscaler already keeps text faithful.');
    if (item.action === 'skip' && reason('engine_lacks'))
      sentences.push('Left off: this version cannot run it.');
    if (item.action === 'set' && item.estimate && item.estimate.seconds > 0)
      sentences.push(`Adds ${timeText(item.estimate).text}.`);
    const rejected: string[] = [];
    for (const option of (item.rejected ?? []).slice(0, 2)) {
      if (rejected.length >= 2 || rejectedCount >= 6) break;
      const args = option.reason.args;
      let text = '';
      switch (option.reason.code) {
        case 'too_heavy':
          text = `needs ${Number((Number(args.needs_mb) / 1024).toFixed(1))} GB, ${args.shared_memory ? 'this computer' : 'this graphics card'} has ${Number((Number(args.has_mb) / 1024).toFixed(1))} GB`;
          break;
        case 'slower':
          text =
            args.seconds && args.chosen_seconds
              ? `${duration(Number(args.seconds))} instead of ${duration(Number(args.chosen_seconds)).replace(/^about /, '')}`
              : `about ${Number(Number(args.factor).toFixed(1))} times as long`;
          break;
        case 'lower_quality':
          text = content ? `less detail on ${content}` : 'less detail';
          break;
        case 'not_for_content':
          text = `made for ${Array.isArray(args.content) ? args.content.join(', ') : String(args.content ?? 'other content')}`;
          break;
        case 'licence':
          text = 'its licence needs your OK in the library first';
          break;
        case 'not_preset':
          text = 'it is not one of the preset models';
          break;
        case 'not_installed':
          text = `a ${formatBytes(Number(args.bytes))} download`;
          break;
      }
      if (text) {
        rejected.push(`Not ${modelName(option.id)}: ${text}.`);
        rejectedCount++;
      }
    }
    if (!sentences.length && !rejected.length) return [];
    return [{ label: label(item.element), text: sentences.join(' '), rejected }];
  });
}

export const keepUnits = (text: string): string =>
  text.replace(/(\d(?:\.\d+)?) (s|min|h)\b/g, '$1\u00a0$2');

export function quickerText(alt: AutopilotAlternative, modelName: (id: string) => string) {
  const rough = alt.estimate.source === 'catalog' || alt.main_estimate.source === 'catalog';
  const time = rough
    ? `about ${Math.round(alt.main_estimate.seconds / alt.estimate.seconds)} times as fast · rough estimate`
    : `${timeText(alt.estimate).text} instead of ${timeText(alt.main_estimate).text.replace(/^about /, '')}`;
  const changes = alt.notes.flatMap((note) => {
    if (note.code === 'upscaler_switch')
      return [
        `${modelName(String(note.args.model_id))} instead of ${modelName(String(note.args.previous_model_id))}`,
      ];
    if (note.code === 'removed_fix') return [`no ${label(String(note.args.fix))} fix`];
    return [];
  });
  return { time, detail: changes.join(' · ') };
}

export function moreDetailText(
  alt: AutopilotAlternative,
  modelName: (id: string) => string,
  deviceName?: string,
) {
  const estimate = timeText(alt.estimate, { form: 'line', modelName, deviceName });
  const modelId = alt.generative?.model_id ?? alt.change.upscaler_model_id ?? '';
  const resolved = modelId ? modelName(modelId) : '';
  const name = resolved && resolved !== 'a model' ? resolved : 'Kandinsky ImageSR';
  return {
    time: `${estimate.text}${estimate.label ? ` · ${estimate.label}` : ''}`,
    title: estimate.title,
    warning: `${name} redraws fine detail. It is not recovered from the photo.`,
    useTitle: `Uses ${name} for the upscale. Fine texture will be new, not the photo's own. Undo brings your settings back.`,
  };
}

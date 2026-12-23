import { contentDisplayName } from './autopilot';
import { formatBytes } from './format';
import { strengthLabel } from './fixRows';
import { formatNumber, translate, type Translator } from './i18n';
import { stepLabel as catalogStepLabel } from './modelCopy';
import { timeText } from './timeText';
import { STEPS } from './steps';
import type { AutopilotAlternative, AutopilotExplainItem, AutopilotPlan } from './types';

const cap = (s: string) => (s ? s[0].toUpperCase() + s.slice(1).replaceAll('_', ' ') : '');
const duration = (seconds: number, tr: Translator) => timeText(seconds, undefined, tr).text;
const label = (element: string, tr: Translator) => {
  const key = element.split(':').pop() ?? element;
  if (key === 'deflicker') return tr('modelCatalog.step.deflicker');
  const step = STEPS.find((entry) => entry.id === key || entry.fix_kind === key);
  if (step) return catalogStepLabel(step.id, tr) || step.label;
  if (key === 'content') return tr('enhance.panel.content.label');
  if (key === 'size' || key === 'output_scale') return tr('modelLibrary.kv.size');
  if (key === 'upscaler') return tr('enhance.panel.upscalerSlot');
  return cap(key);
};

export function explainPlan(
  plan: AutopilotPlan,
  modelName: (id: string) => string,
  tr: Translator = translate,
) {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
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
        tr(seen.sure ? 'suggestions.explain.seenKindSure' : 'suggestions.explain.seenKindLikely', {
          kind: cap(String(seen.kind)),
          rawKind: String(seen.kind),
        }),
      );
    if (size) {
      const scale = plan.change?.output_scale ?? Number(item.chosen);
      if (size.reason === 'small' && size.width && size.height && scale > 0)
        sentences.push(
          tr('suggestions.explain.sizeSmall', {
            scale: fmtInt(scale),
            width: fmtInt(Number(size.width)),
            height: fmtInt(Number(size.height)),
          }),
        );
      else if (String(size.reason).startsWith('already_upscaled'))
        sentences.push(tr('suggestions.explain.sizeAlreadyUpscaled'));
      else if (size.reason === 'high_res' && size.megapixels)
        sentences.push(tr('suggestions.explain.sizeHighRes', { mp: String(size.megapixels) }));
    }
    if (reason('target_size_set')) sentences.push(tr('suggestions.explain.targetSizeKept'));
    if (reason('kept_setting') && item.element === 'content' && item.chosen)
      sentences.push(
        tr('suggestions.explain.contentKept', {
          content: cap(contentDisplayName(item.chosen, false, tr)),
        }),
      );
    if (reason('same_size') && item.element === 'upscaler')
      sentences.push(tr('suggestions.explain.sameSizeNoUpscaler'));
    if (item.element === 'upscaler' && name) {
      if (reason('pinned'))
        sentences.push(tr('suggestions.explain.pinned', { name, quality: cap(plan.quality) }));
      else if (reason('quality_rank') && reason('fits'))
        sentences.push(
          // The content is a word of its own: German and Chinese cannot glue it to "model".
          content
            ? tr('suggestions.explain.bestModelFor', {
                name,
                content: contentDisplayName(content, false, tr),
                quality: cap(plan.quality),
              })
            : tr('suggestions.explain.bestModel', { name, quality: cap(plan.quality) }),
        );
      else if (reason('content_fit'))
        sentences.push(
          tr('suggestions.explain.madeFor', {
            name,
            content: contentDisplayName(
              String(reason('content_fit')?.content ?? content),
              false,
              tr,
            ),
          }),
        );
    }
    if (item.element.startsWith('fix:')) {
      const level = String(found?.level ?? '');
      const defect = String(found?.defect ?? item.element.split(':')[1]);
      if (item.action === 'skip') {
        if (reason('chance'))
          sentences.push(tr('suggestions.explain.skip.chance', { level, defect }));
        else if (reason('time') || reason('quick_time_gate')) {
          const seconds = Number((reason('time') ?? reason('quick_time_gate'))?.seconds);
          sentences.push(
            seconds > 0
              ? tr('suggestions.explain.skip.quickTimeWithDuration', {
                  duration: duration(seconds, tr),
                })
              : tr('suggestions.explain.skip.quickTime'),
          );
        } else if (reason('not_measured'))
          sentences.push(tr('suggestions.explain.skip.notMeasured'));
        else if (reason('one_fix_only')) {
          const otherArg = reason('one_fix_only')?.other;
          sentences.push(
            tr('suggestions.explain.skip.oneFixOnly', {
              other: otherArg ? label(String(otherArg), tr) : tr('suggestions.explain.anotherFix'),
            }),
          );
        } else if (reason('film_grain_kept'))
          sentences.push(tr('suggestions.explain.skip.filmGrainKept'));
      } else if (found && name) {
        const at =
          strength && typeof strength.strength === 'number'
            ? tr('suggestions.explain.fixAtStrength', {
                strength: strengthLabel(strength.strength, tr),
              })
            : '';
        const places =
          found.places != null && found.of != null
            ? tr('suggestions.explain.fixPlaces', {
                places: fmtInt(Number(found.places)),
                total: fmtInt(Number(found.of)),
              })
            : '';
        sentences.push(tr('suggestions.explain.fixFound', { name, at, level, defect, places }));
      }
      const helped = reason('helped');
      if (helped && Number(helped.count) > 0) {
        const count = Number(helped.count);
        sentences.push(
          count < 20
            ? tr('suggestions.explain.helpedCount', {
                helped: fmtInt(
                  Number(helped.helped_count ?? Math.round(Number(helped.chance) * count)),
                ),
                total: fmtInt(count),
              })
            : tr('suggestions.explain.helpedPercent', {
                percent: fmtInt(Math.round(Number(helped.chance) * 100)),
              }),
        );
      }
    }
    const faces = reason('faces_seen');
    if (faces && !reason('faces_sharp') && Number(faces.count) > 0) {
      const count = Number(faces.count);
      const prefix =
        strength && typeof strength.strength === 'number'
          ? `${strengthLabel(strength.strength, tr)}: `
          : '';
      const faceWords = tr('suggestions.explain.facesCount', { count });
      if (faces.min_face_px) {
        sentences.push(
          tr(
            count === 1
              ? 'suggestions.explain.facesDetailSingle'
              : 'suggestions.explain.facesDetailMulti',
            {
              prefix,
              faces: faceWords,
              px: fmtInt(Number(faces.min_face_px)),
            },
          ),
        );
      } else {
        sentences.push(tr('suggestions.explain.facesDetailPlain', { prefix, faces: faceWords }));
      }
    }
    if (reason('faces_sharp'))
      sentences.push(
        tr('suggestions.explain.facesSharp', {
          count: Number(reason('faces_sharp')?.count ?? 2),
        }),
      );
    if (reason('lowlight_seen')) sentences.push(tr('suggestions.explain.lowlightFound'));
    if (reason('text_seen')) sentences.push(tr('suggestions.explain.textFound'));
    if (item.element === 'step:sharpen' && found)
      sentences.push(tr('suggestions.explain.softnessFound'));
    if (reason('scan_seen')) sentences.push(tr('suggestions.explain.interlacedFound'));
    if (reason('shake_seen')) sentences.push(tr('suggestions.explain.cameraShakeFound'));
    if (reason('flicker_seen')) sentences.push(tr('suggestions.explain.flickerFound'));
    if (item.action === 'skip' && reason('same_size') && item.element.startsWith('step:'))
      sentences.push(tr('suggestions.explain.skip.sameSize'));
    if (item.action === 'skip' && reason('media_kind'))
      sentences.push(tr('suggestions.explain.skip.mediaKind'));
    if (item.action === 'skip' && reason('bit_depth'))
      sentences.push(tr('suggestions.explain.skip.bitDepth'));
    if (item.action === 'skip' && reason('no_model'))
      sentences.push(tr('suggestions.explain.skip.noModel'));
    if (item.action === 'skip' && reason('faithful_upscaler'))
      sentences.push(tr('suggestions.explain.skip.faithfulUpscaler'));
    if (item.action === 'skip' && reason('engine_lacks'))
      sentences.push(tr('suggestions.explain.skip.engineLacks'));
    if (item.action === 'set' && item.estimate && item.estimate.seconds > 0)
      sentences.push(
        tr('suggestions.explain.addsTime', { time: timeText(item.estimate, undefined, tr).text }),
      );
    const rejected: string[] = [];
    for (const option of (item.rejected ?? []).slice(0, 2)) {
      if (rejected.length >= 2 || rejectedCount >= 6) break;
      const args = option.reason.args;
      let text = '';
      switch (option.reason.code) {
        case 'too_heavy':
          text = tr(
            args.shared_memory
              ? 'suggestions.explain.rejected.tooHeavyComputer'
              : 'suggestions.explain.rejected.tooHeavyCard',
            {
              needs: String(Number((Number(args.needs_mb) / 1024).toFixed(1))),
              has: String(Number((Number(args.has_mb) / 1024).toFixed(1))),
            },
          );
          break;
        case 'slower':
          text =
            args.seconds && args.chosen_seconds
              ? tr('suggestions.explain.rejected.slowerTimes', {
                  slower: duration(Number(args.seconds), tr),
                  chosen: duration(Number(args.chosen_seconds), tr).replace(/^about /, ''),
                })
              : tr('suggestions.explain.rejected.slowerFactor', {
                  factor: String(Number(Number(args.factor).toFixed(1))),
                });
          break;
        case 'lower_quality':
          text = content
            ? tr('suggestions.explain.rejected.lowerQualityContent', {
                content: contentDisplayName(content, false, tr),
              })
            : tr('suggestions.explain.rejected.lowerQuality');
          break;
        case 'not_for_content':
          text = tr('suggestions.explain.rejected.notForContent', {
            content: Array.isArray(args.content)
              ? args.content.map((c) => contentDisplayName(String(c), false, tr)).join(', ')
              : args.content
                ? contentDisplayName(String(args.content), false, tr)
                : tr('suggestions.explain.otherContent'),
          });
          break;
        case 'licence':
          text = tr('suggestions.explain.rejected.licence');
          break;
        case 'not_preset':
          text = tr('suggestions.explain.rejected.notPreset');
          break;
        case 'not_installed':
          text = tr('suggestions.explain.rejected.notInstalled', {
            size: formatBytes(Number(args.bytes)),
          });
          break;
      }
      if (text) {
        rejected.push(
          tr('suggestions.explain.rejected', { model: modelName(option.id), reason: text }),
        );
        rejectedCount++;
      }
    }
    if (!sentences.length && !rejected.length) return [];
    return [{ label: label(item.element, tr), text: sentences.join(' '), rejected }];
  });
}

export const keepUnits = (text: string): string =>
  text.replace(/(\d(?:\.\d+)?) (s|min|h)\b/g, '$1\u00a0$2');

export function quickerText(
  alt: AutopilotAlternative,
  modelName: (id: string) => string,
  tr: Translator = translate,
) {
  const rough = alt.estimate.source === 'catalog' || alt.main_estimate.source === 'catalog';
  const time = rough
    ? tr('suggestions.alt.quickerRough', {
        factor: formatNumber(Math.round(alt.main_estimate.seconds / alt.estimate.seconds), {
          useGrouping: false,
        }),
      })
    : tr('suggestions.alt.quickerTimeInsteadOf', {
        time: timeText(alt.estimate, undefined, tr).text,
        main: timeText(alt.main_estimate, undefined, tr).text.replace(/^about /, ''),
      });
  const changes = alt.notes.flatMap((note) => {
    if (note.code === 'upscaler_switch')
      return [
        tr('suggestions.alt.upscalerSwitch', {
          model: modelName(String(note.args.model_id)),
          previous: modelName(String(note.args.previous_model_id)),
        }),
      ];
    if (note.code === 'removed_fix')
      return [tr('suggestions.alt.noFix', { fix: label(String(note.args.fix), tr) })];
    return [];
  });
  return { time, detail: changes.join(' · ') };
}

export function moreDetailText(
  alt: AutopilotAlternative,
  modelName: (id: string) => string,
  deviceName?: string,
  tr: Translator = translate,
) {
  const estimate = timeText(alt.estimate, { form: 'line', modelName, deviceName }, tr);
  const modelId = alt.generative?.model_id ?? alt.change.upscaler_model_id ?? '';
  const resolved = modelId ? modelName(modelId) : '';
  const name = resolved && resolved !== 'a model' ? resolved : 'Kandinsky ImageSR';
  return {
    time: `${estimate.text}${estimate.label ? ` · ${estimate.label}` : ''}`,
    title: estimate.title,
    warning: tr('suggestions.alt.moreDetailWarning', { model: name }),
    useTitle: tr('suggestions.alt.moreDetailUseTitle', { model: name }),
  };
}

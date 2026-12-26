import type { AutopilotAlternative, AutopilotExplainItem, Estimate } from '../src/lib/types';

const estimate = (seconds: number, source: Estimate['source'] = 'probe'): Estimate => ({
  seconds,
  low: seconds,
  high: seconds,
  source,
  measured_at: null,
  parts: [],
});
export const explanation: AutopilotExplainItem[] = [
  {
    element: 'content',
    action: 'keep',
    chosen: 'photo',
    because: [{ code: 'seen_kind', args: { kind: 'photo', sure: true } }],
    rejected: [],
  },
  {
    element: 'upscaler',
    action: 'set',
    chosen: 'realplksr_nomoswebphoto_x4',
    because: [
      { code: 'quality_rank', args: {} },
      { code: 'fits', args: {} },
    ],
    rejected: [
      {
        id: 'hat_l_x4_imagenet',
        reason: { code: 'slower', args: { factor: 3, seconds: 180, chosen_seconds: 60 } },
      },
    ],
  },
  {
    element: 'fix:noise',
    action: 'set',
    chosen: 'nafnet_sidd_width64',
    because: [
      { code: 'found', args: { level: 'strong', defect: 'noise', places: 8, of: 9 } },
      { code: 'strength', args: { strength: 1 } },
      { code: 'helped', args: { chance: 0.84, count: 9, helped_count: 8 } },
    ],
    rejected: [],
    estimate: estimate(40),
  },
];
export const quicker: AutopilotAlternative = {
  kind: 'quicker',
  plan_id: 'quicker-1',
  change: {
    fix: 'noise',
    model_id: 'nafnet_sidd_width64',
    strength: 1,
    upscaler_model_id: 'localsr_quick_x4_v1',
  },
  estimate: estimate(120),
  main_estimate: estimate(540),
  saved_seconds: 420,
  download_bytes: 0,
  sets_preset: 'quick',
  notes: [
    {
      code: 'upscaler_switch',
      args: { previous_model_id: 'realplksr_nomoswebphoto_x4', model_id: 'localsr_quick_x4_v1' },
    },
  ],
};

export const moreDetail: AutopilotAlternative = {
  kind: 'more_detail',
  plan_id: 'more-detail-1',
  change: {
    fix: '',
    model_id: '',
    strength: 1,
    upscaler_model_id: 'kandinsky_imagesr_2_q8',
  },
  estimate: estimate(840, 'anchor'),
  main_estimate: estimate(540, 'probe'),
  saved_seconds: -300,
  download_bytes: 4_400_000_000,
  generative: { model_id: 'kandinsky_imagesr_2_q8', creativity: 'faithful' },
  notes: [
    {
      code: 'fits',
      args: { needs_mb: 16_384, has_mb: 16_384, shared_memory: true },
    },
    {
      code: 'look_rule',
      args: {
        rule_id: 'damage_4x',
        data_version: 'guide-2026-12',
        hf_ratio: 0.14,
        long_side: 1600,
      },
    },
  ],
};

export const slowMoreDetail = estimate(42 * 60, 'anchor');

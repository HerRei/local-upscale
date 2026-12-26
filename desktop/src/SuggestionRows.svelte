<script lang="ts">
  /**
   * The two lines under Content in YOUR PHOTO (docs/design/autopilot.md, 4.1): `Found`, what the
   * check saw, and `Suggested`, the one change it would make, with `Use`. A finding or a suggestion
   * changes nothing by itself; only `Use` does.
   */
  import { tick } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import WhyPlan from './WhyPlan.svelte';
  import { keepUnits, moreDetailText, quickerText } from './lib/explainPlan';
  import ImproveEstimate from './ImproveEstimate.svelte';
  import { timeText } from './lib/timeText';
  import { modelDisplayName } from './lib/modelNames';
  import { measurement, measurementOutcome, partialMeasurement } from './lib/improveEstimate';
  import {
    MODEL_MISSING_SENTENCE,
    changeNamesComingSoon,
    contentDisplayName,
    offerRows,
    runUse,
    suggestionView,
    type CheckDownload,
    type OfferStep,
  } from './lib/autopilot';
  import { t } from './lib/i18n';
  import { fixLabel } from './lib/modelCopy';
  import { available } from './lib/comingSoon';
  import {
    DEREFLECT_FAMILY,
    dereflectDefault,
    dereflectModels,
    dereflectSizeName,
  } from './lib/dereflect';
  import { editDevice } from './lib/editing';
  import { downloadFailureText, type DownloadFailure } from './lib/downloadProgress';
  import { formatBytes, formatRoughDuration } from './lib/format';
  import { modelTime, NO_SPEEDS, type ModelSpeedsAnswer, type SpeedEntry } from './lib/modelTime';
  import { displayName } from './lib/plan';
  import { isMixedMedia, scopeLabel, showScopeSwitch } from './lib/ownSettings';
  import { strengthLabel, strengthOf } from './lib/fixRows';
  import { keepsSteps } from './lib/videoEngines';
  import type {
    AppSnapshot,
    AutopilotAlternative,
    AutopilotPlan,
    AutopilotPlanCost,
    FixKind,
    MediaItem,
    ModelDownloadStatus,
    UiSettings,
  } from './lib/types';

  function defaultRadioGroupKeydown(event: KeyboardEvent): void {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0;
    if (!step && event.key !== 'Home' && event.key !== 'End') return;
    const button = event.currentTarget as HTMLButtonElement;
    const group = button.closest('[role="radiogroup"]');
    if (!group) return;
    const buttons = Array.from(
      group.querySelectorAll<HTMLButtonElement>('button[role="radio"]:not(:disabled)'),
    );
    if (!buttons.length) return;
    event.preventDefault();
    const current = buttons.indexOf(button);
    const nextIndex =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? buttons.length - 1
          : ((current < 0 ? 0 : current) + step + buttons.length) % buttons.length;
    buttons[nextIndex].focus();
    buttons[nextIndex].click();
  }

  export let snapshot: AppSnapshot;
  export let settings: UiSettings;
  export let selectedMedia: MediaItem | undefined;
  export let qualityName: string;
  /** The queue is running: `Use` and `Undo` change settings, which are locked then. */
  export let locked = false;
  export let lockedTitle = '';
  export let check: (mediaId: string) => Promise<void>;
  /** Downloads the check's model; settles when the download has ended, however it ended. */
  export let download: (modelId: string) => Promise<void>;
  export let cancelDownload: (modelId: string) => Promise<void> = async () => {};
  /** The downloads running now, and what the failed ones said, by model id. */
  export let downloads: Map<string, ModelDownloadStatus> = new Map();
  export let downloadFailures: Record<string, DownloadFailure> = {};
  export let use: (planId: string, offers?: string[]) => Promise<void>;
  export let undo: () => Promise<void>;
  /** Refreshes time and download cost when optional offers are added (W-11). */
  export let suggestionCost:
    ((planId: string, offers: string[]) => Promise<AutopilotPlanCost>) | undefined = undefined;
  /** Whether Preview in the Suggested block is offered for the open photo. */
  export let previewOffered = false;
  /** Whether this suggestion's comparison is open in the preview. */
  export let previewing = false;
  export let preview: (plan: AutopilotPlan, offers?: string[]) => void = () => {};
  /** Dismiss also ends a comparison of this plan on the photo. */
  export let dismiss: (() => void) | undefined = undefined;
  /** Render as the Custom Recipe card under the Recipe bar. */
  export let card = false;
  /** Opens the recipe save editor so an applied custom recipe can be saved to Recipes. */
  export let onSaveRecipe: (() => void) | undefined = undefined;
  /** Switches Content to Photo and Quality to Best so Auto recipe can inspect when currently on Custom/Illustration. */
  export let onMakePhotoPreset: (() => Promise<void> | void) | undefined = undefined;
  /** This computer's measured speeds, for the time a change adds. */
  export let loadSpeeds: (device: string) => Promise<ModelSpeedsAnswer> = async () => NO_SPEEDS;
  /** Updates remembered settings such as `suggest_look`. */
  export let updateSettings: ((patch: Partial<UiSettings>) => void) | undefined = undefined;
  /** Keyboard navigation for the Look radios. */
  export let radioGroupKeydown: (event: KeyboardEvent) => void = defaultRadioGroupKeydown;

  let dismissedPlanId = '';
  let revealed = false;
  let pendingCheckMediaId = '';
  /** The plan a `Switch … & suggest` click answered; a new plan that is still not offered ends the wait. */
  let pendingFromPlanId = '';
  let seenMediaId = '';
  /** Optional offers the user moved into the suggestion via `Add` (W-11). */
  let addedOffers: OfferStep[] = [];
  let offerCost: AutopilotPlanCost | null = null;
  let offerCostToken = 0;
  type LookChoice = NonNullable<UiSettings['suggest_look']>;
  $: lookLabels = {
    strict: $t('suggestions.look.strict'),
    natural: $t('suggestions.look.natural'),
    more_detail: $t('suggestions.look.moreDetail'),
  } as Record<LookChoice, string>;
  let lookPending: {
    target: LookChoice;
    prevPlan: AutopilotPlan | undefined;
    prevPlanId: string;
    prevMediaId: string;
    prevSignature: string;
  } | null = null;
  let lookAnnouncement = '';
  $: if ((selectedMedia?.id ?? '') !== seenMediaId) {
    seenMediaId = selectedMedia?.id ?? '';
    revealed = false;
    pendingCheckMediaId = '';
    lookPending = null;
    lookAnnouncement = '';
    addedOffers = [];
    offerCost = null;
    offerCostToken += 1;
  }
  $: if (
    pendingCheckMediaId &&
    plan &&
    plan.media_id === pendingCheckMediaId &&
    !locked &&
    (plan.check === 'not_checked' || plan.check === 'model_missing' || plan.check === 'failed')
  ) {
    pendingFromPlanId = '';
    const mediaId = pendingCheckMediaId;
    pendingCheckMediaId = '';
    if (plan.check === 'model_missing') void startDownload(checkModelId);
    else void run('check', () => check(mediaId));
  }

  $: if (
    pendingCheckMediaId &&
    pendingFromPlanId &&
    plan?.media_id === pendingCheckMediaId &&
    plan.check === 'not_offered' &&
    plan.plan_id !== pendingFromPlanId
  ) {
    pendingCheckMediaId = '';
    pendingFromPlanId = '';
  }

  /** Triggered by the `Auto recipe` button in the Recipe bar. */
  export function triggerAutoRecipe(mediaId?: string): void {
    revealed = true;
    dismissedPlanId = '';
    const targetId = mediaId ?? selectedMedia?.id ?? '';
    if (!targetId || locked) return;
    if (!plan || plan.media_id !== targetId) {
      pendingCheckMediaId = targetId;
      return;
    }
    if (plan.check === 'model_missing') {
      pendingCheckMediaId = '';
      void startDownload(checkModelId);
    } else if (plan.check === 'not_checked' || plan.check === 'failed') {
      pendingCheckMediaId = '';
      void run('check', () => check(targetId));
    }
  }

  /** What a refused or failed request said; `where` is the row it belongs under. */
  let problem: {
    where: 'check' | 'use' | 'undo';
    alternative?: boolean;
    refused?: boolean;
    message: string;
    retry: () => Promise<void>;
  } | null = null;
  let speeds: ModelSpeedsAnswer = NO_SPEEDS;
  let speedKey = '';

  let plan: AutopilotPlan | undefined;
  let rememberedPlan: AutopilotPlan | undefined;
  let rememberedSettings = '';
  $: {
    const incoming = snapshot.runtime.autopilot;
    const currentSettings = JSON.stringify(settings);
    if (
      incoming?.reason.code === 'busy' &&
      rememberedPlan &&
      incoming.media_id === rememberedPlan.media_id &&
      (currentSettings === rememberedSettings ||
        Boolean(
          incoming.applied &&
          (incoming.applied.plan_id === rememberedPlan.plan_id ||
            rememberedPlan.alternatives?.some(
              (alternative) => alternative.plan_id === incoming.applied?.plan_id,
            )),
        ))
    ) {
      plan = { ...rememberedPlan, applied: incoming.applied };
    } else {
      plan = incoming;
      if (incoming?.check === 'checked' && incoming.reason.code !== 'busy') {
        rememberedPlan = incoming;
        rememberedSettings = currentSettings;
      } else if (
        incoming?.reason.code !== 'busy' ||
        currentSettings !== rememberedSettings ||
        incoming.media_id !== rememberedPlan?.media_id
      ) {
        rememberedPlan = undefined;
      }
    }
  }
  $: models = snapshot.catalog.models;
  $: change = plan?.change;
  $: megapixels = selectedMedia ? (selectedMedia.width * selectedMedia.height) / 1_000_000 : 0;
  $: device = settings.device_id;
  $: if (plan && !('estimate' in plan)) void askSpeeds(`${device}|${plan.state}`);
  // A new plan (another state, photo or setting) clears what a refused request said.
  let seenPlan = '';
  $: if ((plan?.plan_id ?? '') !== seenPlan) {
    seenPlan = plan?.plan_id ?? '';
    problem = null;
    addedOffers = [];
    offerCost = null;
    offerCostToken += 1;
  }

  // The first click on `Check this photo · … download` asks for the model and, once it has
  // arrived, for the check of that photo: the click already said so.
  let asked: { token: number; modelId: string; mediaId: string } | null = null;
  /** The download was seen running, and the check has been asked for. */
  let sawDownload = false;
  let checkAsked = false;
  let askToken = 0;
  $: checkModelId =
    plan?.check === 'model_missing'
      ? String(plan.reason.args.model_id ?? '')
      : (asked?.modelId ?? '');
  $: entry = downloads.get(checkModelId);
  $: failure = downloadFailures[checkModelId];
  $: if (asked && entry) sawDownload = true;
  // Another photo: the click no longer applies. Once the check is under way it has done its part.
  $: if (asked && plan && plan.media_id !== asked.mediaId) asked = null;
  $: if (asked && checkAsked && plan && plan.check !== 'not_checked') asked = null;
  $: checkDownload = ((): CheckDownload | undefined => {
    if (failure) return { phase: 'failed', message: downloadFailureText(failure, false).detail };
    if (entry) {
      if (entry.status === 'queued') return { phase: 'waiting' };
      if (entry.phase === 'verifying') return { phase: 'verifying' };
      return { phase: 'downloading', percent: Math.round(entry.progress) };
    }
    if (asked) return sawDownload || checkAsked ? { phase: 'done' } : { phase: 'waiting' };
    return undefined;
  })();

  async function startDownload(modelId: string): Promise<void> {
    const mediaId = plan?.media_id ?? '';
    askToken += 1;
    const mine = askToken;
    sawDownload = false;
    checkAsked = false;
    asked = { token: mine, modelId, mediaId };
    try {
      await download(modelId);
    } catch {
      /* the failure is shown by its own row */
    }
    await tick();
    if (!asked || asked.token !== mine) return;
    const ready =
      plan?.check === 'not_checked' &&
      plan.media_id === mediaId &&
      selectedMedia?.id === mediaId &&
      !locked;
    if (!ready) {
      asked = null;
      return;
    }
    checkAsked = true;
    await run('check', () => check(mediaId));
    if (problem && asked?.token === mine) asked = null;
  }

  async function stopDownload(modelId: string): Promise<void> {
    askToken += 1;
    asked = null;
    try {
      await cancelDownload(modelId);
    } catch {
      /* it was gone already */
    }
  }

  async function askSpeeds(key: string): Promise<void> {
    if (key === speedKey || plan?.state !== 'suggest') return;
    speedKey = key;
    try {
      const answer = await loadSpeeds(device);
      if (speedKey === key) speeds = answer;
    } catch {
      /* no time is shown */
    }
  }

  /** The time the change adds: the new models' time on this media, less any replaced models. */
  function addedSeconds(): number | undefined {
    if (!plan || !change || megapixels <= 0) return undefined;
    const frames =
      selectedMedia?.kind === 'video' ? Math.max(1, selectedMedia.frame_count || 1) : 1;
    const timeOf = (modelId: string): number | undefined => {
      if (!modelId) return undefined;
      const model = models.find((entry) => entry.model_id === modelId);
      if (!model) return undefined;
      const single = modelTime({
        model,
        catalog: models,
        speeds: speeds.speeds as SpeedEntry[],
        benchmark: snapshot.latest_benchmark,
        deviceId: device,
        neuralEngine: false,
        reference: { megapixels, job: '', spoken: '' },
      })?.seconds;
      return single === undefined ? undefined : single * frames;
    };

    const hasMulti =
      change.content !== undefined ||
      change.output_scale !== undefined ||
      change.upscaler_model_id !== undefined ||
      Boolean(change.fixes?.length) ||
      Boolean(change.steps?.length) ||
      change.video_deflicker !== undefined;

    if (!hasMulti) {
      const added = timeOf(change.model_id);
      if (added === undefined) return undefined;
      const replaced = settings.fix_stages.find((stage) => stage.fix === change.fix);
      const before = replaced?.model_id ? (timeOf(replaced.model_id) ?? 0) : 0;
      return Math.max(0, added - before);
    }

    let net = 0;
    let timedAny = false;
    let needsModelTiming = false;

    for (const fx of change.fixes ?? []) {
      needsModelTiming = true;
      const added = timeOf(fx.model_id);
      if (added === undefined) continue;
      timedAny = true;
      const replaced = settings.fix_stages.find((stage) => stage.fix === fx.fix);
      const before = replaced?.model_id ? (timeOf(replaced.model_id) ?? 0) : 0;
      net += added - before;
    }

    for (const st of change.steps ?? []) {
      if (!st.model_id) continue;
      needsModelTiming = true;
      const added = timeOf(st.model_id);
      if (added === undefined) continue;
      timedAny = true;
      const replaced = (settings.step_stages ?? []).find((stage) => stage.step === st.step);
      const before = replaced?.model_id ? (timeOf(replaced.model_id) ?? 0) : 0;
      net += added - before;
    }

    const nextScale =
      change.output_scale ??
      (settings.task === 'denoise' ||
      (settings.task === 'video' && settings.video_task === 'denoise')
        ? 1
        : settings.output_scale);
    const curScale =
      settings.task === 'denoise' ||
      (settings.task === 'video' && settings.video_task === 'denoise')
        ? 1
        : settings.output_scale;

    if (nextScale === 1 && curScale > 1 && settings.selected_model_id) {
      const removed = timeOf(settings.selected_model_id);
      if (removed !== undefined) {
        timedAny = true;
        net -= removed;
      }
    } else if (change.upscaler_model_id && nextScale > 1) {
      needsModelTiming = true;
      const added = timeOf(change.upscaler_model_id);
      if (added !== undefined) {
        timedAny = true;
        const before =
          curScale > 1 && settings.selected_model_id
            ? (timeOf(settings.selected_model_id) ?? 0)
            : 0;
        net += added - before;
      }
    }

    if (needsModelTiming && !timedAny) return undefined;
    return Math.max(0, net);
  }

  $: ticked = new Map(
    settings.fix_stages.map((stage) => [
      stage.fix as string,
      { model_id: stage.model_id, strength: strengthOf(stage) },
    ]),
  );
  $: tickedSteps = new Set((settings.step_stages ?? []).map((stage) => stage.step));
  $: isVideo = selectedMedia?.kind === 'video' || settings.task === 'video';
  $: defaultColourModel = available(models).find(
    (entry) => entry.native_scale === 1 && entry.fixes?.includes('colour'),
  );
  $: reflectionSizes = dereflectModels(snapshot.edit);
  $: defaultDereflectModel = dereflectDefault(
    reflectionSizes,
    snapshot.capabilities,
    editDevice(snapshot.capabilities, settings),
  );
  $: availableOffers = offerRows(
    plan,
    {
      ticked,
      tickedSteps,
      isVideo,
      features: snapshot.engine?.features,
      colourModelName: defaultColourModel ? displayName(defaultColourModel) : null,
      dereflectModelName: defaultDereflectModel
        ? `${DEREFLECT_FAMILY.label} · ${dereflectSizeName(defaultDereflectModel, reflectionSizes, $t)}`
        : null,
    },
    $t,
  );
  $: if (addedOffers.length > 0) {
    const valid = addedOffers.filter((step) =>
      availableOffers.some((offer) => offer.step === step),
    );
    if (valid.length !== addedOffers.length) {
      addedOffers = valid;
      if (valid.length === 0) {
        offerCost = null;
        offerCostToken += 1;
      }
    }
  }
  $: addedOfferRows = availableOffers.filter((offer) => addedOffers.includes(offer.step));
  $: remainingOfferRows = availableOffers.filter((offer) => !addedOffers.includes(offer.step));

  async function refreshOfferCost(planId: string, nextOffers: OfferStep[]): Promise<void> {
    offerCostToken += 1;
    const token = offerCostToken;
    if (!nextOffers.length || !suggestionCost || !planId) {
      offerCost = null;
      return;
    }
    try {
      const next = await suggestionCost(planId, [...nextOffers]);
      if (offerCostToken === token && plan?.plan_id === planId) {
        offerCost = next;
      }
    } catch {
      if (offerCostToken === token) offerCost = null;
    }
  }

  function addOffer(step: OfferStep): void {
    if (locked || addedOffers.includes(step)) return;
    const next = [...addedOffers, step];
    addedOffers = next;
    void refreshOfferCost(plan?.plan_id ?? '', next);
  }

  function removeOffer(step: OfferStep): void {
    if (locked || !addedOffers.includes(step)) return;
    const next = addedOffers.filter((entry) => entry !== step);
    addedOffers = next;
    void refreshOfferCost(plan?.plan_id ?? '', next);
  }
  $: allCatalogModels = [
    ...models,
    ...(snapshot.catalog.video_models ?? []),
    ...(snapshot.catalog.photo_models ?? []),
  ];
  $: view = suggestionView(
    plan,
    {
      ticked,
      tickedSteps,
      isVideo,
      deflicker: settings.deflicker,
      models: allCatalogModels,
      modelName: (id) => {
        const model = models.find((entry) => entry.model_id === id);
        if (model) return displayName(model);
        const videoModel = snapshot.catalog.video_models?.find((entry) => entry.model_id === id);
        if (videoModel) return videoModel.name;
        const photoModel = snapshot.catalog.photo_models?.find((entry) => entry.model_id === id);
        if (photoModel) return photoModel.name.split(' — ')[0];
        return id;
      },
      photoName: (id) =>
        snapshot.media.find((item) => item.id === id)?.name ??
        (isVideo ? $t('suggestions.other.anotherVideo') : $t('suggestions.other.anotherPhoto')),
      addedSeconds:
        plan && 'estimate' in plan
          ? plan.estimate?.seconds
          : speeds && change
            ? addedSeconds()
            : undefined,
      qualityName,
      formatBytes,
      formatTime: formatRoughDuration,
      download: checkDownload,
      previewOffered,
    },
    $t,
  );

  $: suggested = view?.suggested;
  $: suggestLook =
    settings.suggest_look === 'strict' || settings.suggest_look === 'more_detail'
      ? settings.suggest_look
      : 'natural';
  $: appliedHere = Boolean(plan?.applied && plan.applied.media_id === plan.media_id);
  $: sharedUseTitle = (() => {
    if (
      !selectedMedia ||
      selectedMedia.own_settings ||
      !showScopeSwitch(settings.task, snapshot.media, selectedMedia)
    ) {
      return '';
    }
    const mixed = isMixedMedia(snapshot.media);
    const labels = scopeLabel(selectedMedia.kind, mixed, $t);
    const key = mixed
      ? 'suggestions.sharedUseTitle.file'
      : selectedMedia.kind === 'video'
        ? 'suggestions.sharedUseTitle.video'
        : 'suggestions.sharedUseTitle.photo';
    return $t(key, { one: labels.one });
  })();
  $: showLook = Boolean(
    !isVideo &&
    plan?.check === 'checked' &&
    (plan.faithful_available || plan.look_available || suggestLook !== 'natural') &&
    !appliedHere,
  );
  $: lookChoices = (['strict', 'natural', 'more_detail'] as const).filter(
    (value) =>
      value === 'natural' ||
      value === suggestLook ||
      (value === 'strict' ? plan?.faithful_available : plan?.look_available),
  );
  $: canShowAlternatives = Boolean(
    !isVideo &&
    plan?.check === 'checked' &&
    ['suggest', 'matches'].includes(plan.state) &&
    !appliedHere,
  );
  $: quicker = canShowAlternatives
    ? plan?.alternatives?.find(
        (entry) =>
          entry.kind === 'quicker' &&
          entry.saved_seconds > 0 &&
          entry.estimate.seconds > 0 &&
          !changeNamesComingSoon(entry.change, allCatalogModels),
      )
    : undefined;
  $: moreDetail = canShowAlternatives
    ? plan?.alternatives?.find(
        (entry) =>
          entry.kind === 'more_detail' &&
          entry.estimate.seconds > 0 &&
          !changeNamesComingSoon(entry.change, allCatalogModels),
      )
    : undefined;
  $: deviceName = snapshot.capabilities.devices.find(
    (entry) => entry.id === settings.device_id,
  )?.name;
  $: quickerCopy = quicker
    ? quickerText(quicker, (id) => modelDisplayName(snapshot, id, true), $t)
    : undefined;
  $: moreDetailCopy = moreDetail
    ? moreDetailText(moreDetail, (id) => modelDisplayName(snapshot, id, true), deviceName, $t)
    : undefined;
  $: strictTiming = suggestLook === 'strict' ? plan?.strict_timing : undefined;
  $: slower =
    strictTiming &&
    (!strictTiming.natural || strictTiming.strict.seconds >= 2 * strictTiming.natural.seconds)
      ? strictTiming.natural
        ? $t('suggestions.alt.quickerTimeInsteadOf', {
            time: timeText(strictTiming.strict, { form: 'line', deviceName }, $t).text,
            main:
              timeText(strictTiming.natural, { form: 'line', deviceName }, $t).bareText ??
              timeText(strictTiming.natural, { form: 'line', deviceName }, $t).text,
          })
        : timeText(strictTiming.strict, { form: 'line', deviceName }, $t).text
      : '';
  $: strictDamageNote =
    !isVideo &&
    suggestLook === 'strict' &&
    plan?.findings.some(
      (finding) =>
        ['noise', 'jpeg', 'blur', 'halos'].includes(finding.defect) &&
        finding.sure &&
        ['clear', 'strong'].includes(finding.level),
    )
      ? $t('suggestions.look.strictDamageNote')
      : '';
  $: insteadShown = Boolean((quicker && quickerCopy) || (moreDetail && moreDetailCopy));
  $: moreDetailSlowText = plan?.more_detail_too_slow
    ? timeText(plan.more_detail_too_slow, { form: 'line', deviceName }, $t).text
    : '';
  $: slowSentence = moreDetailSlowText
    ? $t('suggestions.alt.moreDetailTooSlow', { time: moreDetailSlowText })
    : '';
  $: lookTip = [
    $t('suggestions.look.tip'),
    settings.quality === 'quick' ? $t('suggestions.look.tipQuickNote') : '',
    slowSentence && !insteadShown ? slowSentence : '',
  ]
    .filter(Boolean)
    .join(' ');
  $: insteadTip = [$t('suggestions.instead.tip'), slowSentence].filter(Boolean).join(' ');
  $: canPreviewMain = Boolean(
    previewOffered &&
    !(
      plan?.change?.output_scale === 1 &&
      !plan.change.fix &&
      !plan.change.fixes?.length &&
      !plan.change.steps?.length &&
      !plan.change.upscaler_model_id
    ),
  );
  function canPreviewAlternative(alt: AutopilotAlternative): boolean {
    return Boolean(
      previewOffered &&
      !(
        alt.change.output_scale === 1 &&
        !alt.change.fix &&
        !alt.change.fixes?.length &&
        !alt.change.steps?.length &&
        !alt.generative
      ),
    );
  }
  function planSignature(value: AutopilotPlan | undefined): string {
    if (!value) return '';
    return JSON.stringify({
      state: value.state,
      change: value.change ?? null,
      alternatives: (value.alternatives ?? []).map((entry) => ({
        kind: entry.kind,
        plan_id: entry.plan_id,
        change: entry.change,
      })),
      slow: value.more_detail_too_slow?.seconds ?? null,
    });
  }
  function setLook(next: LookChoice): void {
    if (locked || suggestLook === next) return;
    lookAnnouncement = '';
    lookPending = {
      target: next,
      prevPlan: snapshot.runtime.autopilot,
      prevPlanId: plan?.plan_id ?? '',
      prevMediaId: plan?.media_id ?? '',
      prevSignature: planSignature(plan),
    };
    updateSettings?.({ suggest_look: next });
  }
  $: if (lookPending) {
    const incoming = snapshot.runtime.autopilot;
    if (
      !incoming ||
      incoming.media_id !== lookPending.prevMediaId ||
      incoming.check !== 'checked'
    ) {
      lookPending = null;
    } else if (
      incoming !== lookPending.prevPlan &&
      (incoming.plan_id !== lookPending.prevPlanId ||
        planSignature(incoming) !== lookPending.prevSignature ||
        suggestLook === lookPending.target)
    ) {
      const changed = planSignature(incoming) !== lookPending.prevSignature;
      const label = lookLabels[lookPending.target];
      lookAnnouncement = $t(
        changed ? 'suggestions.look.announceUpdated' : 'suggestions.look.announceSame',
        { label },
      );
      lookPending = null;
    }
  }
  $: effectiveEstimate =
    addedOffers.length > 0 && offerCost && 'estimate' in offerCost
      ? offerCost.estimate
      : plan && 'estimate' in plan
        ? plan.estimate
        : undefined;
  $: effectiveDownloadBytes =
    addedOffers.length > 0 && offerCost ? offerCost.download_bytes : (plan?.download_bytes ?? 0);
  $: planTime =
    effectiveEstimate !== undefined
      ? timeText(
          effectiveEstimate,
          {
            form: 'line',
            modelName: (id) => modelDisplayName(snapshot, id, true, $t),
            deviceName: snapshot.capabilities.devices.find(
              (entry) => entry.id === settings.device_id,
            )?.name,
          },
          $t,
        )
      : null;
  $: planScope = plan ? { kind: 'plan' as const, plan_id: plan.plan_id } : null;
  $: planTitle =
    planScope && $measurementOutcome?.scope === JSON.stringify(planScope)
      ? partialMeasurement(
          $measurementOutcome.progress,
          (id) => modelDisplayName(snapshot, id, true, $t),
          $t,
        ) || planTime?.title
      : planTime?.title;
  $: ownsProbe = Boolean(
    planScope &&
    $measurement?.scope === JSON.stringify(planScope) &&
    ($measurement.pending ||
      (snapshot.runtime.speed_probe?.state === 'running' &&
        snapshot.runtime.speed_probe.scope_key === $measurement.id)),
  );
  $: planCost =
    effectiveEstimate !== undefined
      ? [
          planTime && effectiveEstimate
            ? effectiveEstimate?.seconds
              ? `${$t('suggestions.cost.adds', { time: planTime.text })}${planTime.label ? ` · ${planTime.label}` : ''}`
              : $t('suggestions.cost.noExtraTime')
            : $t('benchmark.speeds.noTimeYet'),
          effectiveDownloadBytes > 0
            ? $t('enhance.fix.downloadSize', { size: formatBytes(effectiveDownloadBytes) })
            : '',
        ]
          .filter(Boolean)
          .join(' · ')
      : suggested && 'cost' in suggested
        ? suggested.cost
        : effectiveDownloadBytes > 0
          ? $t('enhance.fix.downloadSize', { size: formatBytes(effectiveDownloadBytes) })
          : '';
  $: refused = problem?.where === 'use' && Boolean(problem.refused);
  $: hasMultiChange = Boolean(
    change &&
    (change.content !== undefined ||
      change.output_scale !== undefined ||
      change.upscaler_model_id !== undefined ||
      (change.fixes !== undefined && change.fixes.length > 1) ||
      (change.steps !== undefined && change.steps.length > 0) ||
      Boolean(change.remove_fixes?.length || change.remove_steps?.length) ||
      change.video_deflicker !== undefined),
  );
  $: singleFixChange =
    change && !hasMultiChange
      ? change.fixes?.length === 1
        ? change.fixes[0]
        : change.fix && change.model_id
          ? { fix: change.fix, model_id: change.model_id, strength: change.strength }
          : null
      : null;
  $: stepRow = singleFixChange
    ? {
        name: fixLabel(singleFixChange.fix as FixKind, $t) || singleFixChange.fix,
        detail: `${(() => {
          const model = models.find((entry) => entry.model_id === singleFixChange.model_id);
          return model ? displayName(model) : singleFixChange.model_id;
        })()} · ${strengthLabel(singleFixChange.strength, $t)}`,
      }
    : null;
  $: cardScopeFix = (() => {
    if (!onMakePhotoPreset || plan?.check !== 'not_offered') return null;
    const { code, args } = plan.reason;
    if (code === 'main_model') {
      if (isVideo) {
        const chosenVideo = snapshot.catalog.video_models?.find(
          (entry) => entry.model_id === String(args.model_id ?? settings.selected_video_model_id),
        );
        if (keepsSteps(chosenVideo)) return null;
        return {
          body: $t('suggestions.card.scopeFix.perFrameBody'),
          actionLabel: $t('suggestions.card.scopeFix.perFrameAction'),
        };
      }
      if (args.model_id === 'custom') {
        return {
          body: $t('suggestions.card.scopeFix.customModelBody'),
          actionLabel: $t('suggestions.card.scopeFix.switchToBest'),
        };
      }
      return {
        body: $t('suggestions.card.scopeFix.faithfulBody'),
        actionLabel: $t('suggestions.card.scopeFix.faithfulAction'),
      };
    }
    if (code === 'not_photo') {
      if (args.content === 'astro') return null;
      const currentKind = contentDisplayName(String(args.content ?? ''), isVideo, $t);
      return {
        body: $t(
          isVideo
            ? 'suggestions.card.scopeFix.contentBodyVideo'
            : 'suggestions.card.scopeFix.contentBodyPhoto',
          { kind: currentKind },
        ),
        actionLabel: $t(
          isVideo
            ? 'suggestions.card.scopeFix.contentActionVideo'
            : 'suggestions.card.scopeFix.contentActionPhoto',
        ),
      };
    }
    if (code === 'quality') {
      return {
        body: $t('suggestions.card.scopeFix.qualityBody'),
        actionLabel: $t('suggestions.card.scopeFix.switchToBest'),
      };
    }
    if (code === 'size') {
      return {
        body: $t('suggestions.card.scopeFix.sizeBody', { scale: Number(args.scale) }),
        actionLabel: $t('suggestions.card.scopeFix.sizeAction'),
      };
    }
    return null;
  })();
  $: cardNotOfferedBody = (() => {
    if (plan?.check !== 'not_offered') return '';
    if (cardScopeFix) return cardScopeFix.body;
    const { code, args } = plan.reason;
    if (code === 'several_photos') {
      return $t(
        isVideo
          ? 'suggestions.card.notOffered.severalVideo'
          : 'suggestions.card.notOffered.severalPhoto',
        { count: Number(args.count) },
      );
    }
    if (code === 'hdr') {
      return $t('suggestions.card.notOffered.hdr');
    }
    if (code === 'too_small') {
      return $t('suggestions.card.notOffered.tooSmall', { minimum: Number(args.minimum) });
    }
    if ((code === 'not_photo' && args.content === 'astro') || code === 'astro') {
      return $t('suggestions.card.notOffered.astro');
    }
    return view?.found.notOfferedReason ?? view?.found.text ?? '';
  })();
  $: cardLooksClean = Boolean(
    plan?.check === 'checked' &&
    (view?.found.noConfidentFinding || plan?.reason.code === 'no_confident_finding'),
  );
  $: cardFallbackTitle =
    plan?.check === 'checking' || checkDownload || pendingCheckMediaId
      ? $t(isVideo ? 'suggestions.card.inspectingVideo' : 'suggestions.card.inspectingPhoto')
      : cardLooksClean
        ? $t('suggestions.card.looksClean')
        : plan?.check === 'checked' && plan?.state === 'matches'
          ? $t('suggestions.status.alreadyMatches')
          : $t('enhance.panel.suggest');
  $: cardActive = Boolean(
    card &&
    (revealed ||
      (view &&
        (view.other ||
          Boolean(checkDownload) ||
          plan?.check === 'checking' ||
          ((plan?.state === 'suggest' || availableOffers.length > 0) &&
            dismissedPlanId !== (plan?.plan_id ?? '')) ||
          (suggested && 'undo' in suggested && suggested.undo) ||
          Boolean(problem)))),
  );

  // Reveal a newly inserted refusal without moving keyboard focus or animating the inspector.
  function revealRefusal(node: HTMLElement): void {
    const reveal = () => {
      if (!node.isConnected) return;
      const scroller = node.closest<HTMLElement>('.inspector-scroll');
      if (scroller) {
        const sr = scroller.getBoundingClientRect();
        const nr = node.getBoundingClientRect();
        const top = sr.top + scroller.clientTop;
        const bottom = top + scroller.clientHeight;
        if (nr.bottom > bottom) {
          scroller.scrollTop += nr.bottom - bottom + 8;
        } else if (nr.top < top) {
          scroller.scrollTop -= top - nr.top + 8;
        }
      } else {
        node.scrollIntoView?.({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
      }
    };
    requestAnimationFrame(() => {
      reveal();
      requestAnimationFrame(reveal);
    });
  }

  async function doUse(planId: string, offers?: readonly string[]): Promise<void> {
    problem = null;
    const alternative = planId !== plan?.plan_id;
    const outcome = await runUse(use, planId, offers);
    if (outcome.ok) return;
    problem = {
      where: 'use',
      alternative,
      refused: outcome.refused,
      message: outcome.message,
      retry: () => doUse(planId, offers),
    };
  }

  async function run(where: 'check' | 'undo', task: () => Promise<void>): Promise<void> {
    problem = null;
    try {
      await task();
    } catch (failure) {
      const message = failure instanceof Error ? failure.message : String(failure);
      // The row already offers the download: the host's sentence would say it twice.
      if (where === 'check' && message === MODEL_MISSING_SENTENCE) return;
      problem = { where, message, retry: () => run(where, task) };
    }
  }

  function foundAction(kind: string): void {
    if (kind === 'download') void startDownload(checkModelId);
    else if (kind === 'retry_download') void startDownload(checkModelId);
    else if (kind === 'cancel') void stopDownload(checkModelId);
    else void run('check', () => check(plan?.media_id ?? ''));
  }
</script>

{#if card}
  {#if cardActive}
    <div
      class="recipe-draft"
      class:applied={Boolean(suggested && !('change' in suggested) && suggested.undo)}
      role="group"
      aria-label={$t('suggestions.card.title')}
    >
      {#if !view}
        <div class="recipe-draft-head">
          <span class="recipe-draft-title">
            {$t(isVideo ? 'suggestions.card.inspectingVideo' : 'suggestions.card.inspectingPhoto')}
          </span>
        </div>
        <div class="suggestion-line" role="status">
          <span class="suggestion-text">
            {$t(isVideo ? 'suggestions.card.startingVideo' : 'suggestions.card.startingPhoto')}
          </span>
        </div>
      {:else}
        {#if view.other}
          <div class="recipe-draft-other">
            <span class="suggestion-text">{view.other.text}</span>
            <button
              type="button"
              class="link-button"
              disabled={locked}
              title={locked ? lockedTitle : undefined}
              on:click={() => void run('undo', undo)}
            >
              {$t('paint.bar.undo')}
            </button>
          </div>
        {/if}
        {#if suggested && 'change' in suggested}
          <div class="recipe-draft-head">
            <span class="recipe-draft-title">{$t('suggestions.card.title')}</span>
          </div>
          {#if showLook}
            <div class="panel-row look-row">
              <div class="panel-key">
                <span class="panel-label" id="suggest-look-label">
                  {$t('suggestions.look.label')}
                </span><HelpTip label={$t('suggestions.look.label')} text={lookTip} />
              </div>
              <div
                class="seg-inline look-switch"
                class:three-looks={lookChoices.length === 3}
                role="radiogroup"
                aria-labelledby="suggest-look-label"
              >
                {#each lookChoices as value (value)}<button
                    type="button"
                    role="radio"
                    aria-checked={suggestLook === value}
                    tabindex={suggestLook === value ? 0 : -1}
                    class:active={suggestLook === value}
                    disabled={locked}
                    title={locked ? lockedTitle : undefined}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setLook(value)}
                  >
                    {lookLabels[value]}
                  </button>{/each}
              </div>
            </div>
          {/if}
          <div class="recipe-draft-finding">
            <span>
              {$t('suggestions.found.line', { text: view.found.text })}
            </span>{#if view.found.tip}<HelpTip
                label={$t('suggestions.found.label')}
                text={view.found.tip}
              />{/if}
          </div>
          {#if stepRow || addedOfferRows.length > 0}
            {#if !stepRow}
              <span class="suggestion-text">
                {suggested.change}{strictDamageNote ? ` ${strictDamageNote}` : ''}
              </span>
            {/if}
            <ul class="recipe-draft-steps">
              {#if stepRow}
                <li>
                  <span class="recipe-step-name">+ {stepRow.name}</span>
                  <span class="recipe-step-detail">{stepRow.detail}</span>
                </li>
              {/if}
              {#each addedOfferRows as offer (offer.step)}
                <li title={offer.title}>
                  <span class="recipe-step-name">+ {offer.rowLabel}</span>
                  <span class="recipe-step-end">
                    <span class="recipe-step-detail">{offer.defaultValue}</span>
                    <button
                      type="button"
                      class="link-button"
                      disabled={locked}
                      title={locked ? lockedTitle : undefined}
                      aria-label={$t('suggestions.action.removeStepAria', { row: offer.rowLabel })}
                      on:click={() => removeOffer(offer.step)}
                    >
                      {$t('settings.general.linuxMenu.remove')}
                    </button>
                  </span>
                </li>
              {/each}
            </ul>
          {:else}
            <span class="suggestion-text">
              {suggested.change}{strictDamageNote ? ` ${strictDamageNote}` : ''}
            </span>
          {/if}
          {#if remainingOfferRows.length > 0}
            <div class="offers-block">
              <div class="offers-head">
                <span>{$t('suggestions.alsoPossible')}</span><HelpTip
                  label={$t('suggestions.alsoPossible')}
                  text={$t('suggestions.alsoPossibleTip')}
                />
              </div>
              <ul class="offers-list" role="list">
                {#each remainingOfferRows as offer (offer.step)}
                  <li class="offer-row" title={offer.title}>
                    <span class="offer-label">{offer.label}</span>
                    <button
                      type="button"
                      class="link-button"
                      disabled={locked}
                      title={locked ? lockedTitle : undefined}
                      aria-label={$t('suggestions.action.addStepAria', { row: offer.rowLabel })}
                      on:click={() => addOffer(offer.step)}
                    >
                      {$t('settings.general.linuxMenu.add')}
                    </button>
                  </li>
                {/each}
              </ul>
            </div>
          {/if}
          {#if slower && !lookPending}
            <div class="suggestion-cost">
              <span>{$t('suggestions.slower', { time: keepUnits(slower) })}</span>
            </div>
          {/if}
          {#if lookPending}
            <div class="suggestion-cost estimate-cost">
              <span>{$t('suggestions.look.updating')}</span>
            </div>
          {:else if planCost || effectiveEstimate?.improve}<div
              class="suggestion-cost estimate-cost"
            >
              {#if !ownsProbe}<span
                  title={planTitle}
                  aria-describedby="suggest-estimate-description"
                >
                  {#if planTime && effectiveEstimate}<span aria-hidden="true">{planCost}</span><span
                      class="visually-hidden"
                    >
                      {`${effectiveEstimate.seconds ? $t('suggestions.cost.adds', { time: planTime.spoken }) : $t('suggestions.cost.noExtraTime')}${effectiveDownloadBytes > 0 ? `, ${$t('enhance.fix.downloadSize', { size: formatBytes(effectiveDownloadBytes) })}` : ''}`}
                    </span>{:else}{planCost}{/if}
                </span><span id="suggest-estimate-description" class="visually-hidden">
                  {planTitle}
                </span>{/if}{#if snapshot.engine?.features.includes('speed_probe_v1') || effectiveEstimate?.improve}<ImproveEstimate
                  estimate={effectiveEstimate}
                  scope={planScope}
                  progress={snapshot.runtime.speed_probe}
                  busy={Boolean(snapshot.runtime.active_job_id) ||
                    snapshot.jobs.some(
                      (job) => job.status === 'queued' || job.status === 'starting',
                    )}
                  modelName={(id) => modelDisplayName(snapshot, id, true)}
                />{/if}
            </div>{/if}
          {#if plan?.check === 'checked'}<WhyPlan
              {plan}
              modelName={(id) => modelDisplayName(snapshot, id, true)}
            />{/if}
          <div class="suggestion-buttons">
            <!-- The three answers to a suggestion sit together, the weakest first. -->
            <button
              type="button"
              class="link-button muted suggestion-dismiss"
              on:click={() => {
                dismissedPlanId = plan?.plan_id ?? '';
                revealed = false;
                lookPending = null;
                lookAnnouncement = '';
                addedOffers = [];
                offerCost = null;
                offerCostToken += 1;
                dismiss?.();
              }}
            >
              {$t('modelLibrary.downloads.dismiss')}
            </button>
            {#if canPreviewMain || (previewOffered && addedOffers.length > 0)}<button
                type="button"
                class="button compact"
                disabled={locked}
                aria-pressed={previewing}
                title={locked
                  ? $t('modelPicker.availableWhenFinished')
                  : $t('suggestions.preview.cardTitle')}
                on:click={() =>
                  plan && preview(plan, addedOffers.length > 0 ? [...addedOffers] : undefined)}
              >
                {$t('shell.mainTabs.preview')}
              </button>{/if}
            <button
              type="button"
              class="button compact suggestion-use"
              disabled={locked}
              title={locked ? lockedTitle : sharedUseTitle || undefined}
              on:click={() => void doUse(plan?.plan_id ?? '', addedOffers)}
            >
              {$t('engine.action.use')}
            </button>
          </div>
        {:else if suggested && suggested.undo}
          <div class="recipe-draft-head">
            <span class="recipe-draft-title">
              {['quicker', 'more_detail', 'strict'].includes(plan?.applied?.kind ?? '')
                ? $t('suggestions.card.inUseTitle')
                : $t('suggestions.card.activeTitle')}
            </span>
            <div class="recipe-draft-links">
              {#if onSaveRecipe}<button
                  type="button"
                  class="link-button"
                  disabled={locked}
                  on:click|stopPropagation={onSaveRecipe}
                >
                  {$t('suggestions.action.saveEllipsis')}
                </button>{/if}
              <button
                type="button"
                class="link-button muted"
                disabled={locked}
                title={locked ? lockedTitle : undefined}
                on:click={() => void run('undo', undo)}
              >
                {$t('paint.bar.undo')}
              </button>
            </div>
          </div>
          <div class="recipe-draft-finding">
            <span>
              {plan?.applied?.kind === 'quicker'
                ? $t('suggestions.alt.quickerInUse')
                : plan?.applied?.kind === 'more_detail'
                  ? $t('suggestions.alt.moreDetailInUse')
                  : view.found.text}
            </span>{#if view.found.tip}<HelpTip
                label={$t('suggestions.found.label')}
                text={view.found.tip}
              />{/if}
          </div>
        {:else}
          <div class="recipe-draft-head">
            <span class="recipe-draft-title-group">
              <span class="recipe-draft-title">
                {cardFallbackTitle}
              </span>{#if view.found.tip}<HelpTip
                  label={cardFallbackTitle}
                  text={view.found.tip}
                />{/if}
            </span>
            {#if plan?.check !== 'checking' && !checkDownload}
              <button
                type="button"
                class="link-button muted"
                on:click={() => {
                  dismissedPlanId = plan?.plan_id ?? '';
                  revealed = false;
                  pendingCheckMediaId = '';
                  lookPending = null;
                  lookAnnouncement = '';
                  addedOffers = [];
                  offerCost = null;
                  offerCostToken += 1;
                  dismiss?.();
                }}
              >
                {$t('common.close')}
              </button>
            {/if}
          </div>
          {#if showLook}
            <div class="panel-row look-row">
              <div class="panel-key">
                <span class="panel-label" id="suggest-look-label">
                  {$t('suggestions.look.label')}
                </span><HelpTip label={$t('suggestions.look.label')} text={lookTip} />
              </div>
              <div
                class="seg-inline look-switch"
                class:three-looks={lookChoices.length === 3}
                role="radiogroup"
                aria-labelledby="suggest-look-label"
              >
                {#each lookChoices as value (value)}<button
                    type="button"
                    role="radio"
                    aria-checked={suggestLook === value}
                    tabindex={suggestLook === value ? 0 : -1}
                    class:active={suggestLook === value}
                    disabled={locked}
                    title={locked ? lockedTitle : undefined}
                    on:keydown={radioGroupKeydown}
                    on:click={() => setLook(value)}
                  >
                    {lookLabels[value]}
                  </button>{/each}
              </div>
            </div>
          {/if}
          {#if pendingCheckMediaId && (plan?.check === 'not_checked' || plan?.check === 'not_offered')}
            <div class="suggestion-line" role="status">
              <span class="suggestion-text">
                {$t(isVideo ? 'suggestions.card.checkingVideo' : 'suggestions.card.checkingPhoto')}
              </span>
            </div>
          {:else if plan?.check === 'not_offered'}
            <div class="suggestion-line" role="status">
              <span class="suggestion-text">{cardNotOfferedBody}</span>
            </div>
            {#if cardScopeFix && onMakePhotoPreset}
              <div class="suggestion-buttons">
                <button
                  type="button"
                  class="button compact suggestion-use"
                  disabled={locked}
                  on:click={async () => {
                    const targetId = selectedMedia?.id ?? '';
                    pendingFromPlanId = plan?.plan_id ?? '';
                    await onMakePhotoPreset?.();
                    if (targetId) pendingCheckMediaId = targetId;
                    triggerAutoRecipe(targetId);
                  }}
                >
                  {cardScopeFix.actionLabel}
                </button>
              </div>
            {/if}
          {:else if cardLooksClean}
            {#if view.found.text && !view.found.noConfidentFinding}
              <div class="recipe-draft-finding">
                <span>{$t('suggestions.found.line', { text: view.found.text })}</span>
              </div>
            {/if}
            <div class="suggestion-line" role="status">
              <span class="suggestion-text">
                {suggested && 'text' in suggested
                  ? suggested.text
                  : $t(
                      isVideo ? 'suggestions.card.cleanVideo' : 'suggestions.card.cleanPhoto',
                    )}{strictDamageNote ? ` ${strictDamageNote}` : ''}
              </span>
            </div>
          {:else}
            {#if plan?.check === 'checked' && view.found.text}
              <div class="recipe-draft-finding">
                <span>{$t('suggestions.found.line', { text: view.found.text })}</span>
              </div>
            {/if}
            {#if !(plan?.check === 'checked' && suggested && 'text' in suggested)}
              <div class="suggestion-line" role="status">
                {#if view.found.text && plan?.check !== 'checked'}<span
                    class="suggestion-text"
                    title={view.found.title}
                  >
                    {view.found.text}
                  </span>{/if}
                {#if view.found.action}
                  <button
                    type="button"
                    class="link-button suggestion-action"
                    on:click={() => foundAction(view?.found.action?.kind ?? 'check')}
                  >
                    {view.found.action.label}
                  </button>
                {/if}
              </div>
            {/if}
            {#if suggested && 'text' in suggested}
              {@const notSuggestedParts = $t('suggestions.notSuggested.prefix', {
                reason: '\u0000',
              }).split('\u0000')}
              {@const notSuggestedPrefix = notSuggestedParts[0] ?? ''}
              {@const notSuggestedSuffix = notSuggestedParts[1] ?? ''}
              {@const skippedReason =
                notSuggestedPrefix &&
                suggested.text.startsWith(notSuggestedPrefix) &&
                (!notSuggestedSuffix || suggested.text.endsWith(notSuggestedSuffix))
                  ? suggested.text.slice(
                      notSuggestedPrefix.length,
                      notSuggestedSuffix ? -notSuggestedSuffix.length : undefined,
                    )
                  : ''}
              <div class="suggestion-line" role="status">
                <span class="suggestion-text">
                  {plan?.state === 'matches'
                    ? $t('suggestions.card.alreadyMatchesBody')
                    : skippedReason
                      ? $t('suggestions.card.skippedPrefix', {
                          reason: skippedReason,
                        })
                      : suggested.text}{strictDamageNote ? ` ${strictDamageNote}` : ''}
                </span>
              </div>
            {/if}
          {/if}
          {#if slower && !lookPending}
            <div class="suggestion-cost">
              <span>{$t('suggestions.slower', { time: keepUnits(slower) })}</span>
            </div>
          {/if}
          {#if lookPending}<div class="suggestion-cost estimate-cost">
              <span>{$t('suggestions.look.updating')}</span>
            </div>{/if}
          {#if plan?.check === 'checked' && (plan.state === 'matches' || plan.state === 'nothing_at_quality')}<WhyPlan
              {plan}
              modelName={(id) => modelDisplayName(snapshot, id, true)}
            />{/if}
          {#if availableOffers.length > 0 && !appliedHere}
            {#if addedOfferRows.length > 0}
              <ul class="recipe-draft-steps">
                {#each addedOfferRows as offer (offer.step)}
                  <li title={offer.title}>
                    <span class="recipe-step-name">+ {offer.rowLabel}</span>
                    <span class="recipe-step-end">
                      <span class="recipe-step-detail">{offer.defaultValue}</span>
                      <button
                        type="button"
                        class="link-button"
                        disabled={locked}
                        title={locked ? lockedTitle : undefined}
                        aria-label={$t('suggestions.action.removeStepAria', {
                          row: offer.rowLabel,
                        })}
                        on:click={() => removeOffer(offer.step)}
                      >
                        {$t('settings.general.linuxMenu.remove')}
                      </button>
                    </span>
                  </li>
                {/each}
              </ul>
            {/if}
            {#if remainingOfferRows.length > 0}
              <div class="offers-block">
                <div class="offers-head">
                  <span>{$t('suggestions.alsoPossible')}</span><HelpTip
                    label={$t('suggestions.alsoPossible')}
                    text={$t('suggestions.alsoPossibleTip')}
                  />
                </div>
                <ul class="offers-list" role="list">
                  {#each remainingOfferRows as offer (offer.step)}
                    <li class="offer-row" title={offer.title}>
                      <span class="offer-label">{offer.label}</span>
                      <button
                        type="button"
                        class="link-button"
                        disabled={locked}
                        title={locked ? lockedTitle : undefined}
                        aria-label={$t('suggestions.action.addStepAria', { row: offer.rowLabel })}
                        on:click={() => addOffer(offer.step)}
                      >
                        {$t('settings.general.linuxMenu.add')}
                      </button>
                    </li>
                  {/each}
                </ul>
              </div>
            {/if}
            {#if addedOffers.length > 0 && planCost}
              <div class="suggestion-cost"><span>{planCost}</span></div>
            {/if}
            <div class="suggestion-buttons">
              {#if previewOffered && addedOffers.length > 0}<button
                  type="button"
                  class="button compact"
                  disabled={locked}
                  aria-pressed={previewing}
                  title={locked
                    ? $t('modelPicker.availableWhenFinished')
                    : $t('suggestions.preview.cardTitle')}
                  on:click={() => plan && preview(plan, [...addedOffers])}
                >
                  {$t('shell.mainTabs.preview')}
                </button>{/if}
              <button
                type="button"
                class="button compact suggestion-use"
                disabled={locked || addedOffers.length === 0}
                title={locked
                  ? lockedTitle
                  : addedOffers.length === 0
                    ? $t('suggestions.card.addOfferFirst')
                    : sharedUseTitle || undefined}
                on:click={() => void doUse(plan?.plan_id ?? '', addedOffers)}
              >
                {$t('engine.action.use')}
              </button>
            </div>
          {/if}
        {/if}
      {/if}
      {#if insteadShown && plan}
        <div class="instead">
          <div class="instead-head">
            {$t('suggestions.instead.heading')}
            <HelpTip label={$t('suggestions.instead.heading')} text={insteadTip} />
          </div>
          {#if quicker && quickerCopy}
            <div class="instead-item">
              <div class="instead-row">
                <span>
                  {$t('suggestions.alt.quickerLabel', { time: keepUnits(quickerCopy.time) })}
                </span><span class="instead-actions">
                  {#if canPreviewAlternative(quicker)}<button
                      type="button"
                      class="link-button"
                      disabled={locked}
                      aria-label={$t('suggestions.alt.quickerPreviewAria')}
                      title={locked ? $t('modelPicker.availableWhenFinished') : undefined}
                      on:click={() =>
                        plan &&
                        preview({
                          ...plan,
                          plan_id: quicker.plan_id,
                          change: quicker.change,
                          state: 'suggest',
                        })}
                    >
                      {$t('shell.mainTabs.preview')}
                    </button>{/if}
                  <button
                    type="button"
                    class="button compact"
                    disabled={locked}
                    aria-label={$t('suggestions.alt.quickerUseAria')}
                    title={locked
                      ? lockedTitle
                      : [
                          quicker.sets_preset === 'quick'
                            ? $t('suggestions.alt.quickerSwitchesPreset')
                            : $t('suggestions.alt.leavesOut', {
                                fix: String(
                                  quicker.notes.find((n) => n.code === 'removed_fix')?.args.fix ??
                                    $t('suggestions.alt.aStep'),
                                ),
                              }),
                          sharedUseTitle,
                        ]
                          .filter(Boolean)
                          .join(' ')}
                    on:click={() => void doUse(quicker.plan_id)}
                  >
                    {$t('engine.action.use')}
                  </button>
                </span>
              </div>
              {#if quickerCopy.detail}<div class="instead-detail">{quickerCopy.detail}</div>{/if}
            </div>
          {/if}
          {#if moreDetail && moreDetailCopy}
            <div class="instead-item">
              <div class="instead-row">
                <span class="instead-copy">
                  <span title={moreDetailCopy.title || undefined}>
                    {$t('suggestions.alt.moreDetailLabel', {
                      time: keepUnits(moreDetailCopy.time),
                    })}{moreDetail.download_bytes > 0
                      ? ` · ${$t('suggestions.alt.moreDetailDownload', {
                          size: formatBytes(moreDetail.download_bytes).replace(
                            / (\S+)$/,
                            '\u00a0$1',
                          ),
                        })}`
                      : ''}
                  </span><span class="pill labs">{$t('common.labs')}</span>
                </span>
                <span class="instead-actions">
                  {#if canPreviewAlternative(moreDetail)}<button
                      type="button"
                      class="link-button"
                      disabled={locked}
                      aria-label={$t('suggestions.alt.moreDetailPreviewAria')}
                      title={locked ? $t('modelPicker.availableWhenFinished') : undefined}
                      on:click={() =>
                        plan &&
                        preview({
                          ...plan,
                          plan_id: moreDetail.plan_id,
                          change: moreDetail.change,
                          state: 'suggest',
                        })}
                    >
                      {$t('shell.mainTabs.preview')}
                    </button>{/if}
                  <button
                    type="button"
                    class="button compact"
                    disabled={locked}
                    aria-label={$t('suggestions.alt.moreDetailUseAria')}
                    aria-describedby="instead-more-detail-warning"
                    title={locked
                      ? lockedTitle
                      : [moreDetailCopy.useTitle, sharedUseTitle].filter(Boolean).join(' ') ||
                        undefined}
                    on:click={() => void doUse(moreDetail.plan_id)}
                  >
                    {$t('engine.action.use')}
                  </button>
                </span>
              </div>
              <div class="instead-detail" id="instead-more-detail-warning">
                {moreDetailCopy.warning}
              </div>
            </div>
          {/if}
        </div>
      {/if}
      <span class="visually-hidden" role="status" aria-live="polite">{lookAnnouncement}</span>
      {#if problem}
        <div class="suggestion-line" role="status">
          {#if problem.where === 'check'}
            <span class="suggestion-text">{problem.message}</span>
          {:else if refused}
            <span use:revealRefusal class="suggestion-text suggestion-refused">
              {$t('suggestions.error.refusedChanged')}
            </span>
          {:else}
            <span class="suggestion-text" title={problem.message}>
              {problem.where === 'use'
                ? $t('suggestions.error.couldNotUse')
                : $t('suggestions.error.couldNotUndo')}
            </span>
            <button type="button" class="link-button" on:click={() => void problem?.retry()}>
              {$t('common.tryAgain')}
            </button>
          {/if}
        </div>
      {/if}
    </div>
  {/if}
{:else if view}<div
    class="suggestion-rows"
    role="group"
    aria-label={$t('settings.labs.suggestions.label')}
  >
    {#if view.other}
      <div class="panel-row suggestion-other">
        <div class="panel-key"></div>
        <div class="suggestion-line">
          <span class="suggestion-text">{view.other.text}</span>
          <button
            type="button"
            class="link-button"
            disabled={locked}
            title={locked ? lockedTitle : undefined}
            on:click={() => void run('undo', undo)}
          >
            {$t('paint.bar.undo')}
          </button>
        </div>
      </div>
    {/if}
    <div class="panel-row suggestion-found">
      <div class="panel-key">
        <span class="panel-label">{$t('suggestions.found.label')}</span>{#if view.found.tip}<HelpTip
            label={$t('suggestions.found.label')}
            text={view.found.tip}
          />{/if}
      </div>
      <div class="suggestion-line" role={view.found.title ? 'status' : undefined}>
        {#if view.found.text}<span class="suggestion-text" title={view.found.title}>
            {view.found.text}
          </span>{/if}
        {#if view.found.action}
          <button
            type="button"
            class="link-button suggestion-action"
            on:click={() => foundAction(view?.found.action?.kind ?? 'check')}
          >
            {view.found.action.label}
          </button>
        {/if}
      </div>
    </div>
    {#if problem?.where === 'check'}
      <div class="panel-row suggestion-error" role="status">
        <div class="panel-key"></div>
        <div class="suggestion-line"><span class="suggestion-text">{problem.message}</span></div>
      </div>
    {/if}
    {#if suggested}
      <div class="panel-row suggestion-suggested">
        <div class="panel-key"><span class="panel-label">{$t('viewer.patch.suggested')}</span></div>
        <div class="suggestion-body">
          {#if 'change' in suggested}
            <span class="suggestion-text">{suggested.change}</span>
            {#if suggested.cost}<span class="suggestion-cost">{suggested.cost}</span>{/if}
            <div class="suggestion-buttons">
              {#if previewOffered}<button
                  type="button"
                  class="button compact"
                  disabled={locked}
                  aria-pressed={previewing}
                  title={locked
                    ? $t('modelPicker.availableWhenFinished')
                    : $t('suggestions.preview.rowTitle')}
                  on:click={() => plan && preview(plan)}
                >
                  {$t('shell.mainTabs.preview')}
                </button>{/if}
              <button
                type="button"
                class="button compact primary"
                disabled={locked}
                title={locked ? lockedTitle : sharedUseTitle || undefined}
                on:click={() => void doUse(plan?.plan_id ?? '')}
              >
                {$t('engine.action.use')}
              </button>
            </div>
          {:else}
            <div class="suggestion-line">
              <span class="suggestion-text">{suggested.text}</span>
              {#if suggested.undo}<button
                  type="button"
                  class="link-button"
                  disabled={locked}
                  title={locked ? lockedTitle : undefined}
                  on:click={() => void run('undo', undo)}
                >
                  {$t('paint.bar.undo')}
                </button>{/if}
            </div>
          {/if}
        </div>
      </div>
    {/if}
    {#if problem && problem.where !== 'check'}
      <div class="panel-row suggestion-error" role="status">
        <div class="panel-key"></div>
        <div class="suggestion-line">
          {#if refused}
            <span use:revealRefusal class="suggestion-text suggestion-refused">
              {$t('suggestions.error.refusedChanged')}
            </span>
          {:else}
            <span class="suggestion-text" title={problem.message}>
              {problem.where === 'use'
                ? $t('suggestions.error.couldNotUse')
                : $t('suggestions.error.couldNotUndo')}
            </span>
            <button type="button" class="link-button" on:click={() => void problem?.retry()}>
              {$t('common.tryAgain')}
            </button>
          {/if}
        </div>
      </div>
    {/if}
  </div>{/if}

<style>
  .look-row {
    grid-template-columns: minmax(64px, auto) minmax(0, 1fr);
    gap: var(--space-3);
  }
  .look-row .panel-key {
    gap: var(--space-2);
    padding-right: 0;
  }
  .look-switch {
    grid-template-columns: minmax(max-content, 1fr) minmax(max-content, 1fr);
  }
  .look-switch.three-looks {
    grid-template-columns: repeat(3, minmax(max-content, 1fr));
  }
  .look-switch button {
    min-height: calc(var(--control-h-compact) * var(--ui-scale));
    padding: 0 var(--space-3);
    font-size: var(--text-sm);
    white-space: nowrap;
  }
  .instead {
    font-size: var(--text-md);
    border-top: 1px solid var(--section-divider);
    padding-top: var(--space-2);
  }
  .instead-item + .instead-item {
    margin-top: var(--space-3);
  }
  .instead-head {
    position: relative;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-weight: 500;
  }
  .instead-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: var(--space-2);
  }
  .instead-copy {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1) var(--space-2);
    min-width: 0;
    flex: 1 1 auto;
  }
  .instead-actions {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    flex-shrink: 0;
  }
  .instead-detail {
    color: var(--secondary);
    font-size: var(--text-sm);
  }
  .suggestion-rows {
    display: grid;
    gap: var(--space-3);
  }
  .suggestion-line {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--space-2) 10px;
    min-width: 0;
  }
  .suggestion-body {
    display: grid;
    gap: var(--space-1);
    min-width: 0;
  }
  .suggestion-text {
    min-width: 0;
    overflow-wrap: anywhere;
    font-size: var(--text-md);
  }
  .suggestion-cost {
    color: var(--secondary);
    font-size: var(--text-md);
  }
  .estimate-cost {
    position: relative;
    padding-bottom: var(--space-2);
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: center;
  }
  .suggestion-buttons {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: var(--space-3);
    margin-top: var(--space-2);
  }
  .suggestion-dismiss {
    margin-right: auto;
  }
  .suggestion-use {
    border-color: color-mix(in srgb, var(--accent) 55%, transparent);
    background: color-mix(in srgb, var(--accent) 12%, transparent);
    color: var(--accent-text);
  }
  .suggestion-use:hover:not(:disabled) {
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 20%, transparent);
  }
  .suggestion-action {
    color: var(--accent-text, var(--text));
  }
  .suggestion-found,
  .suggestion-suggested {
    align-items: start;
  }
  .suggestion-refused {
    scroll-margin-bottom: 1px;
  }
  .suggestion-other .suggestion-text,
  .suggestion-refused {
    color: var(--secondary);
  }
  .recipe-draft {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding: 9px 10px;
    border: 1px solid color-mix(in srgb, var(--accent) 44%, var(--border));
    border-radius: var(--radius-surface);
    background: var(--recess);
  }
  .recipe-draft.applied {
    border-color: var(--border);
  }
  .recipe-draft-head {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-4);
  }
  .recipe-draft-title-group {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
  }
  .recipe-draft-title {
    font-size: var(--text-md);
    font-weight: 600;
    color: var(--text);
  }
  .recipe-draft-links {
    display: inline-flex;
    align-items: center;
    gap: 10px;
  }
  .recipe-draft-other {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--space-4);
    padding-bottom: var(--space-2);
    border-bottom: 1px solid var(--section-divider);
    color: var(--secondary);
  }
  .recipe-draft-finding {
    position: relative;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--secondary);
    font-size: calc(11.5px * var(--ui-scale));
  }
  .recipe-draft-steps {
    list-style: none;
    margin: 0;
    padding: var(--space-3) var(--space-4);
    border: 1px solid var(--hairline);
    border-radius: var(--radius);
    background: var(--panel);
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
  .recipe-draft-steps li {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--space-4);
    font-size: calc(11.5px * var(--ui-scale));
  }
  .recipe-step-name {
    color: var(--text);
    font-weight: 500;
  }
  .recipe-step-detail {
    color: var(--secondary);
    font-size: var(--text-sm);
    text-align: right;
  }
  .recipe-step-end {
    display: inline-flex;
    align-items: baseline;
    gap: var(--space-3);
    flex-shrink: 0;
  }
  .offers-block {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
  .offers-head {
    position: relative;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--secondary);
    font-size: var(--text-sm);
    font-weight: 500;
  }
  .offers-list {
    list-style: none;
    margin: 0;
    padding: 0 0 0 var(--space-3);
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
  .offer-row {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--space-3);
    font-size: calc(11.5px * var(--ui-scale));
  }
  .offer-label {
    min-width: 0;
    color: var(--text);
  }
  .link-button.muted {
    color: var(--secondary);
  }
</style>

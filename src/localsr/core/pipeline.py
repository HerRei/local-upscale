"""Validation and progress math for bounded multi-stage image recipes."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .image_formats import require_ordinary_source
from .memory_errors import Refusal
from .model_catalog import (
    CATALOG_BY_ID,
    PHOTO_CATALOG_BY_ID,
    coming_soon_error_message,
    coming_soon_model,
    resolve_standin_checkpoint,
)
from .steps import (
    DEFAULT_FIX_ORDER,
    DEV_STEPS_ENV,
    FIX_KINDS,
    FIX_STAGE_KINDS,
    IMAGE_PIPELINE_ROLES,
    IMAGE_PRIMARY_STAGE_KINDS,
    LIMITS,
    PHASES,
    STEPS,
    STEPS_BY_ID,
    StepDefinition,
    dev_steps_enabled,
    is_step_stage,
    resolve_step,
    resolved_step_params,
    validate_step_params,
)


@dataclass(frozen=True)
class PipelineStage:
    kind: str
    model_id: str = ""
    model_path: str = ""
    role: str = ""
    fix: str | None = None
    step_id: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    mask_path: str | None = None

    def __post_init__(self) -> None:
        if not self.step_id:
            resolved = self.fix or ("jpeg" if self.kind == "deblock" else self.kind)
            object.__setattr__(self, "step_id", resolved)


_PHASE_INDEX: dict[str, int] = {phase: index for index, phase in enumerate(PHASES)}
_PRIMARY_PHASE = _PHASE_INDEX["primary"]

# Step stages that run their standard implementation when `model_id` is omitted or `'standard'`,
# and accept a matching catalog model when named (Contract C3).
OPTIONAL_MODEL_STEP_IDS: frozenset[str] = frozenset(
    {"repair", "text", "deinterlace", "temporal_denoise", "deflicker"}
)


def _is_video_deflicker(step: StepDefinition, media: str) -> bool:
    return media == "video" and step.id == "deflicker"


# Up to one fix per kind runs before the main model.
MAX_FIX_STAGES = LIMITS.max_fix_stages
_FIX_LIST_TEXT = (
    ", ".join(DEFAULT_FIX_ORDER[:-1]) + f" or {DEFAULT_FIX_ORDER[-1]}"
    if len(DEFAULT_FIX_ORDER) > 1
    else "".join(DEFAULT_FIX_ORDER)
)


class PipelineStageError(RuntimeError):
    def __init__(self, stage: PipelineStage, message: str):
        self.stage = stage
        label = (
            Path(stage.model_path).name
            if stage.model_id == "__custom__" and stage.model_path
            else (stage.model_id or stage.step_id or stage.kind)
        )
        super().__init__(f"{stage.kind} stage ({label}) failed: {message}")

    def __str__(self) -> str:
        # A refusal is written for the status line: "upscale stage (kandinsky_imagesr_2_q8)
        # failed:" in front of it only hides what to change.
        cause = self.__cause__
        if isinstance(cause, Refusal):
            return str(cause)
        # Only a file that cannot be read gets the plain sentence; an error while the model runs
        # (device, memory, disk) keeps its own text, with the file's name instead of __custom__.
        if self.stage.model_id == "__custom__" and self.stage.model_path:
            from .model_adapter import missing_checkpoint_message, unreadable_checkpoint_message

            if isinstance(cause, FileNotFoundError):
                return missing_checkpoint_message(self.stage.model_path)
            if _unreadable_file_error(cause):
                return unreadable_checkpoint_message(self.stage.model_path)
        return super().__str__()


def _unreadable_file_error(error: BaseException | None) -> bool:
    """The error, or one it came from, says the checkpoint's bytes could not be read."""
    import pickle
    import zipfile

    seen = 0
    while error is not None and seen < 6:
        if isinstance(error, (pickle.UnpicklingError, zipfile.BadZipFile, EOFError)):
            return True
        if type(error).__name__ == "SafetensorError":
            return True
        error = error.__cause__ or error.__context__
        seen += 1
    return False


@dataclass(frozen=True)
class ImagePipeline:
    """Validated execution order shared by legacy and staged image requests."""

    stages: tuple[PipelineStage, ...]
    primary_index: int | None

    @property
    def primary(self) -> PipelineStage | None:
        return None if self.primary_index is None else self.stages[self.primary_index]

    @property
    def preprocess_stages(self) -> tuple[PipelineStage, ...]:
        return self.stages if self.primary_index is None else self.stages[: self.primary_index]

    @property
    def postprocess_stages(self) -> tuple[PipelineStage, ...]:
        if self.primary_index is None:
            return ()
        return self.stages[self.primary_index + 1 :]


def resolve_image_pipeline(
    *,
    raw_stages: object,
    model_path: str,
    output_scale: int | None = None,
    media: str = "image",
    resample_only: bool = False,
) -> ImagePipeline:
    """Resolve old requests and check stage paths before loading any model.

    ``resample_only``: the photo is only resized (a target size at or under its own), so even a
    model with a mode at the same size does not run."""
    if resample_only and not model_path and not raw_stages:
        # A target size at or under the photo's own, with no fix: only the resize runs.
        return ImagePipeline((), primary_index=None)
    if output_scale == 1 and not model_path and _is_fix_only_stages(raw_stages, media):
        stages = _parse_fix_only_stages(raw_stages, media)
        return ImagePipeline(stages, primary_index=None)

    stages = parse_pipeline_stages(raw_stages, media=media)
    if not stages:
        stages = (
            PipelineStage(
                kind="restore" if output_scale == 1 else "upscale",
                model_id="legacy-primary",
                model_path=model_path,
            ),
        )
    primary_index = _primary_index(stages)
    pipeline = ImagePipeline(stages, primary_index)
    assert pipeline.primary is not None
    if (
        output_scale == 1
        and pipeline.primary.kind == "upscale"
        and (resample_only or not runs_at_1x(pipeline.primary))
    ):
        # At 1× in Upscale, drop the upscaling stage so the engine never loads or runs an SR model
        # only to resize back.
        return ImagePipeline(
            pipeline.preprocess_stages + pipeline.postprocess_stages, primary_index=None
        )
    standin_primary = (
        resolve_standin_checkpoint(pipeline.primary.model_id)
        if not model_path and pipeline.primary.model_id
        else None
    )
    if standin_primary is not None and Path(pipeline.primary.model_path) == standin_primary:
        return pipeline
    if Path(pipeline.primary.model_path) != Path(model_path):
        raise ValueError("The primary pipeline stage does not match the authenticated job model.")
    return pipeline


def runs_at_1x(stage: PipelineStage) -> bool:
    """Whether the stage's model has a mode of its own at the same size (Kandinsky ImageSR's
    x1 enhancement), so Upscale at 1× still runs it."""
    model = PHOTO_CATALOG_BY_ID.get(stage.model_id)
    return model is not None and 1 in model.scales


def _is_fix_only_stages(raw: object, media: str = "image") -> bool:
    if not isinstance(raw, list) or not raw:
        return False
    for item in raw:
        if not isinstance(item, dict):
            return False
        if item.get("kind") in FIX_STAGE_KINDS and item.get("role") == "fix":
            continue
        raw_kind = str(item.get("kind") or "")
        raw_step = item.get("step")
        if raw_step is None and raw_kind == "deflicker" and media == "video":
            raw_step = "deflicker"
        try:
            step = resolve_step(
                raw_kind,
                fix=item.get("fix"),
                step_id=raw_step,
                steps=STEPS,
            )
        except ValueError:
            return False
        if (not is_step_stage(step) and not _is_video_deflicker(step, media)) or item.get(
            "role"
        ) == "primary":
            return False
    return True


def _parse_fix_only_stages(raw: object, media: str) -> tuple[PipelineStage, ...]:
    if not isinstance(raw, list) or not raw:
        return ()
    _check_stage_count(raw)
    parsed = [_parse_stage_item(item, media) for item in raw]
    fix_count = sum(1 for _, step in parsed if step.is_fix_stage)
    if fix_count > MAX_FIX_STAGES:
        raise ValueError(f"Only {MAX_FIX_STAGES} restoration/deblock stages may run.")
    stages = [stage for stage, _ in parsed]
    _check_each_runs_once(stages, [step for _, step in parsed])
    if media == "image":
        _order_finish_stages(stages)
    return tuple(stages)


def _order_finish_stages(stages: list[PipelineStage]) -> None:
    positions = [
        i for i, stage in enumerate(stages) if stage.step_id in {"dehalo", "sharpen", "grain"}
    ]
    ordered = sorted(
        (stages[i] for i in positions), key=lambda stage: STEPS_BY_ID[stage.step_id].order
    )
    for i, stage in zip(positions, ordered, strict=True):
        stages[i] = stage


def _check_stage_count(raw: list[object]) -> None:
    # Model stages and the steps a job adds by id have separate bounds.
    if len(raw) > LIMITS.max_image_pipeline_stages + LIMITS.max_step_stages:
        raise ValueError(
            f"Image recipes support at most {LIMITS.max_image_pipeline_stages} bounded stages."
        )


def _check_each_runs_once(
    stages: list[PipelineStage] | tuple[PipelineStage, ...], steps: list[StepDefinition]
) -> None:
    fixes = [stage.fix for stage in stages if stage.fix is not None]
    if len(set(fixes)) != len(fixes):
        raise ValueError("Each fix kind may run only once.")
    added = [step.id for step in steps if is_step_stage(step) or step.id == "deflicker"]
    if len(set(added)) != len(added):
        raise ValueError("Each added step may run only once.")


def _parse_stage_item(item: object, media: str) -> tuple[PipelineStage, StepDefinition]:
    if not isinstance(item, dict):
        raise ValueError("Every pipeline stage must be an object.")
    raw_step = item.get("step")
    kind = str(item.get("kind") or "")
    fix = item.get("fix")
    if fix is not None and (not isinstance(fix, str) or fix not in FIX_KINDS):
        raise ValueError(f"Only a restoration stage may name a fix: {_FIX_LIST_TEXT}.")
    if raw_step is None and kind == "deflicker" and media == "video":
        raw_step = "deflicker"
    step = resolve_step(kind, fix=fix, step_id=raw_step, steps=STEPS)
    if not step.in_image_pipeline and not _is_video_deflicker(step, media):
        raise ValueError(f"Unsupported image pipeline stage: {kind or step.id}")
    if media not in step.media:
        raise ValueError(f"The {step.id} step does not run on {media} jobs.")
    if step.dev_only and not dev_steps_enabled():
        raise ValueError(
            f"The {step.id} step is a development step; this engine runs it only with "
            f"{DEV_STEPS_ENV}=1."
        )
    if not kind:
        kind = step.stage_kind or step.id
    model_id = str(item.get("model_id") or "")
    model_path = str(item.get("model_path") or "")
    if step.id in OPTIONAL_MODEL_STEP_IDS:
        if model_id == "standard":
            model_id = ""
            model_path = ""
        elif model_id:
            upcoming = coming_soon_model(model_id)
            if upcoming is not None:
                raise ValueError(coming_soon_error_message(upcoming))
            catalog_model = CATALOG_BY_ID.get(model_id)
            if (
                catalog_model is None
                or step.model_task is None
                or step.model_task not in catalog_model.purposes
            ):
                raise ValueError(f"The {step.id} stage does not support the model {model_id!r}.")
            if not model_path:
                raise ValueError(f"The {step.id} stage requires a model path for {model_id!r}.")
    elif model_id:
        upcoming = coming_soon_model(model_id)
        if upcoming is not None:
            standin = resolve_standin_checkpoint(model_id)
            if standin is None:
                raise ValueError(coming_soon_error_message(upcoming))
            model_path = str(standin)
    if step.needs_model and (not model_id or not model_path):
        raise ValueError(f"The {kind} stage requires a model ID and model path.")
    params = validate_step_params(step, item.get("params"))
    if step.id == "sharpen":
        params = resolved_step_params(step.id, params)
    raw_mask = item.get("mask_path")
    mask_path: str | None = None
    if raw_mask is not None:
        if not isinstance(raw_mask, str) or not raw_mask.strip() or "\0" in raw_mask:
            raise ValueError(f"The {step.id} stage has an invalid mask path.")
        if not step.supports_mask:
            raise ValueError(f"The {step.id} stage does not support a mask.")
        require_ordinary_source(raw_mask)
        mask_path = raw_mask
    if step.requires_mask and mask_path is None:
        raise ValueError(f"The {step.id} stage needs a mask.")
    role = str(item.get("role") or "")
    allowed_roles = IMAGE_PIPELINE_ROLES | ({step.role} if step.role else set())
    if role not in allowed_roles:
        raise ValueError("Unknown pipeline stage role.")
    stage = PipelineStage(
        kind=kind,
        model_id=model_id,
        model_path=model_path,
        role=role,
        fix=fix,
        step_id=step.id,
        params=params,
        mask_path=mask_path,
    )
    return stage, step


def parse_pipeline_stages(raw: object, *, media: str = "image") -> tuple[PipelineStage, ...]:
    if not isinstance(raw, list) or not raw:
        return ()
    _check_stage_count(raw)
    parsed = [_parse_stage_item(item, media) for item in raw]
    stages: list[PipelineStage] = [stage for stage, _ in parsed]
    steps_list: list[StepDefinition] = [step for _, step in parsed]
    # Fixes and the primary; a step stage with a model counts with the added steps.
    model_stages = [step.needs_model and not is_step_stage(step) for step in steps_list]
    if sum(model_stages) > LIMITS.max_image_pipeline_stages:
        raise ValueError(
            f"Image recipes support at most {LIMITS.max_image_pipeline_stages} bounded stages."
        )

    primary_index = _primary_index(stages)
    fix_before = sum(model_stages[:primary_index])
    if fix_before > MAX_FIX_STAGES:
        raise ValueError(
            f"Only {MAX_FIX_STAGES} restoration/deblock stages may precede the primary stage."
        )
    for stage, step, model_stage in zip(
        stages[:primary_index],
        steps_list[:primary_index],
        model_stages[:primary_index],
        strict=True,
    ):
        if model_stage:
            if stage.kind not in FIX_STAGE_KINDS:
                raise ValueError("Only restoration or deblock may precede the primary stage.")
            if stage.role not in {"", "fix"}:
                raise ValueError("Only fix roles may precede the primary stage.")
        else:
            if _PHASE_INDEX[step.phase] >= _PRIMARY_PHASE:
                raise ValueError("Only restoration or deblock may precede the primary stage.")
            if stage.role == "primary":
                raise ValueError("Only fix roles may precede the primary stage.")
    _check_each_runs_once(stages, steps_list)
    if stages[primary_index].role not in {"", "primary"}:
        raise ValueError("The primary stage must have the primary role.")
    for stage, step in zip(
        stages[primary_index + 1 :], steps_list[primary_index + 1 :], strict=True
    ):
        if (
            _PHASE_INDEX[step.phase] <= _PRIMARY_PHASE
            or (not is_step_stage(step) and not _is_video_deflicker(step, media))
            or stage.role == "primary"
        ):
            raise ValueError("Only added steps may follow the primary stage.")
    if media == "image":
        _order_finish_stages(stages)
    return tuple(stages)


def _primary_index(stages: list[PipelineStage] | tuple[PipelineStage, ...]) -> int:
    """The main model's stage: the one named primary, else the upscaler.

    Requests from hosts without several fixes name no roles; their restore-only job has
    one restore stage, which is the primary.
    """
    explicit = [i for i, stage in enumerate(stages) if stage.role == "primary"]
    upscales = [i for i, stage in enumerate(stages) if stage.kind == "upscale"]
    if len(upscales) > 1:
        raise ValueError("An image recipe may contain only one upscale stage.")
    if explicit:
        if len(explicit) != 1 or (upscales and explicit != upscales):
            raise ValueError("An image recipe must contain exactly one primary stage.")
        index = explicit[0]
        if stages[index].kind not in IMAGE_PRIMARY_STAGE_KINDS:
            raise ValueError("The primary stage must restore or upscale.")
        return index
    if upscales:
        return upscales[0]
    if any(stage.role for stage in stages):
        raise ValueError("A restore-only recipe must name its primary stage.")
    restores = [i for i, stage in enumerate(stages) if stage.kind == "restore"]
    if len(restores) != 1:
        raise ValueError("A restore-only recipe must contain exactly one restore stage.")
    return restores[0]

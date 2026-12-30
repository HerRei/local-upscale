import errno
import hashlib
import json
import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from localsr.core.disk_space import available_bytes

if TYPE_CHECKING:
    import urllib.request

logger = logging.getLogger(__name__)

CATALOG_REVISION = "867e7c0ad519aba5d36b5bb4ef4a4a91781914c4"
CATALOG_BASE_URL = (
    f"https://huggingface.co/jaideepsingh/upscale_models/resolve/{CATALOG_REVISION}/HAT"
)
HAT_SOURCE_URL = "https://github.com/XPixelGroup/HAT"
PROJECT_URL = "https://github.com/HerRei/local-upscale"
_RAWFORGE_URL = "https://github.com/rymuelle/RawForge"
_RAWFORGE_ONNX = f"{_RAWFORGE_URL}/releases/download/onnx_v1.0.0/"
_RAWFORGE_AUTHOR = "Ryan Mueller · RawForge"
_RAWFORGE_CREDIT = "TreeNet by Ryan Mueller (RawForge), MIT; trained on RawNIND (CC BY-SA 4.0)"

LICENSE_URLS: dict[str, str] = {
    "Apache-2.0": "https://www.apache.org/licenses/LICENSE-2.0",
    "BSD-3-Clause": "https://opensource.org/license/bsd-3-clause",
    "CC BY 4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC BY-NC-SA 4.0": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
    "MIT": "https://opensource.org/license/mit",
    "MIT OR Apache-2.0": "https://opensource.org/license/mit",
    # Kandinsky ImageSR 2.0: the transformer and pipeline are MIT, its FLUX.1-schnell VAE
    # Apache-2.0. The pinned model card's License section states both.
    "MIT AND Apache-2.0": (
        "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0/blob/"
        "7b97cf49816622f60b1b5282dab0e1d24b553171/README.md#license"
    ),
    "PolyForm-Shield-1.0.0": "https://github.com/HerRei/localsr-app-models/blob/main/NOTICE.md",
}


def license_url_for(license_name: str) -> str:
    """Canonical license text URL for known catalog licenses, or empty when unverified."""
    return LICENSE_URLS.get(license_name.strip(), "")


class ModelAvailability(StrEnum):
    AVAILABLE = "available"
    COMING_SOON = "coming_soon"


class ModelDetail(StrEnum):
    FAITHFUL = "faithful"
    TEXTURE = "texture"
    GENERATIVE = "generative"


class ModelPurpose(StrEnum):
    GENERAL = "general"
    PHOTO = "photo"
    ANIME = "anime"
    ILLUSTRATION = "illustration"
    FILM = "film"
    OLD_VIDEO = "old_video"
    SCANS = "scans"
    ASTRO = "astro"
    RAW = "raw"
    DENOISE = "denoise"
    DEBLUR = "deblur"
    COLORIZE = "colorize"
    RESTORATION = "restoration"
    FACE = "face"
    VIDEO = "video"
    BACKGROUND = "background"
    # Fills painted marks (Dust & scratches); never a fix, upscaler or preset choice.
    INPAINT = "inpaint"
    # Brightens dark photos (Low light, Labs); never a fix, upscaler or preset choice.
    LOWLIGHT = "lowlight"
    # Finds the lines of text in a photo (Text); never a fix, upscaler or preset choice.
    TEXT = "text"
    # Restores aligned face crops (Faces); never a fix, upscaler or preset choice.
    FACE_RECOVERY = "face_recovery"
    # Checks a photo for clear JPEG damage and noise (Suggestions, Labs); never a fix, upscaler
    # or preset choice.
    DIAGNOSIS = "diagnosis"
    # Denoises the sensor data of a camera RAW file (RAW denoise, Labs); never a fix, upscaler
    # or preset choice.
    RAWDENOISE = "rawdenoise"


class QualityTier(IntEnum):
    FAST = 1
    STANDARD = 1
    HIGH = 2
    MAXIMUM = 3
    ULTRA = 4


class SpeedTier(IntEnum):
    SLOW = 1
    MEDIUM = 2
    FAST = 3


@dataclass(frozen=True)
class CatalogModel:
    model_id: str
    name: str
    filename: str
    description: str
    size_bytes: int
    sha256: str
    download_url: str
    architecture: str = "Unknown"
    native_scale: int = 4
    purposes: tuple[ModelPurpose, ...] = (ModelPurpose.GENERAL,)
    quality_tier: QualityTier = QualityTier.STANDARD
    speed_tier: SpeedTier = SpeedTier.MEDIUM
    recommended_halo: int = 16
    source_url: str = HAT_SOURCE_URL
    license_name: str = "Apache-2.0"
    author: str = ""
    memory_factor: float = 1.0
    time_factor: float = 1.0
    speed_factor: float = 1.0
    vram_estimate_mb: int = 0
    # Reciprocal companion ID for general/face model pairs. Empty for
    # models without a compatible companion.
    pair_with: str = ""
    commercial_use_status: str = "allowed"
    # One plain-language line for the model library ("Everyday photos").
    role: str = ""
    # Pipeline stage the checkpoint serves: upscale, deblock, restore, or
    # a step stage such as face_recovery. Derived from purposes and scale when left empty.
    stage: str = ""
    # False keeps a checkpoint out of the Quick and Best presets: the library offers it,
    # and a user can pin it, but no preset picks it on its own (a slow specialist).
    preset_eligible: bool = True
    # Models that are sizes of one design share a family; `variant` names the size in plain
    # words ("Small", "Large"), so the library can offer the sizes side by side.
    family: str = ""
    variant: str = ""
    # Seconds per megapixel of output relative to Real-ESRGAN x4 (1.0), measured by us; 0
    # means not measured, and the model gets no estimated time in the library.
    relative_time: float = 0.0
    # The checkpoint has group norms, so tiles normalised on their own statistics come out in
    # their own tone (a step on every tile border that no halo fixes); the engine then reads
    # the statistics from tiles spread over the photo and shares them (core/tile_statistics.py).
    # Set only where such steps were measured.
    shared_tile_statistics: bool = False
    # Release availability: "available" for downloadable pinned checkpoints, "coming_soon" for
    # planned entries whose weights are not published yet.
    availability: ModelAvailability = ModelAvailability.AVAILABLE
    # Unpublished training losses default to texture.
    detail: ModelDetail = ModelDetail.TEXTURE

    @property
    def stage_kind(self) -> str:
        if self.stage:
            return self.stage
        if self.native_scale > 1:
            return "upscale"
        if ModelPurpose.DENOISE in self.purposes or ModelPurpose.DEBLUR in self.purposes:
            return "restore"
        return "deblock"

    @property
    def fixes(self) -> tuple[str, ...]:
        """Problems a 1× checkpoint fixes, in the vocabulary of the Fix chips."""
        if (
            self.native_scale != 1
            or ModelPurpose.FACE in self.purposes
            or ModelPurpose.SCANS in self.purposes
            or ModelPurpose.ASTRO in self.purposes
            or ModelPurpose.RAW in self.purposes
            or self.stage
            in {"astro", "raw", "inpaint", "lowlight", "face_recovery", "diagnosis", "text"}
        ):
            return ()
        found: list[str] = []
        if ModelPurpose.DENOISE in self.purposes:
            found.append("noise")
        if ModelPurpose.DEBLUR in self.purposes:
            found.append("blur")
        if ModelPurpose.COLORIZE in self.purposes:
            found.append("colour")
        if ModelPurpose.RESTORATION in self.purposes and not found:
            found.append("jpeg")
        return tuple(found)

    @property
    def content(self) -> tuple[str, ...]:
        """Content types the checkpoint is meant for: photo, illustration, film, old_video, face,
        scans, astro, raw."""
        found: list[str] = []
        if ModelPurpose.FACE in self.purposes:
            found.append("face")
        if ModelPurpose.PHOTO in self.purposes or ModelPurpose.GENERAL in self.purposes:
            found.append("photo")
        if ModelPurpose.ILLUSTRATION in self.purposes or ModelPurpose.ANIME in self.purposes:
            found.append("illustration")
        if ModelPurpose.FILM in self.purposes:
            found.append("film")
        if ModelPurpose.OLD_VIDEO in self.purposes:
            found.append("old_video")
        if ModelPurpose.SCANS in self.purposes:
            found.append("scans")
        if ModelPurpose.ASTRO in self.purposes:
            found.append("astro")
        if ModelPurpose.RAW in self.purposes:
            found.append("raw")
        return tuple(found)

    @property
    def rights_status(self) -> str:
        """Checkpoint rights, separate from validation status (support tier)."""
        if self.commercial_use_status == "not-allowed":
            return "non_commercial"
        if self.commercial_use_status != "allowed":
            return "unresolved"
        return "attribution" if self.license_name.upper().startswith("CC") else "verified"

    @property
    def display_name(self) -> str:
        """Catalog name without its role suffix, with ``4x`` written ``×4``."""
        base = self.name.split(" — ", 1)[0]
        return base.replace(" 4x ", " ×4 ").replace(" 2x ", " ×2 ").replace(" 1x ", " ×1 ")

    @property
    def size_megabytes(self) -> float:
        return self.size_bytes / 1_000_000

    @property
    def scale(self) -> int:
        return self.native_scale

    @property
    def file_size_bytes(self) -> int:
        return self.size_bytes

    @property
    def purpose(self) -> ModelPurpose:
        return self.purposes[0] if self.purposes else ModelPurpose.GENERAL

    @property
    def license_url(self) -> str:
        return license_url_for(self.license_name)

    @property
    def terms_acceptance_required(self) -> bool:
        return self.commercial_use_status != "allowed" or "NC" in self.license_name.upper()


# The face detector and landmarks are infrastructure for Faces rather than a Spandrel checkpoint,
# so they deliberately stay out of MODEL_CATALOG and the user-facing model picker. They are
# the two networks of Google's Face Landmarker bundle (a zip: BlazeFace short-range detector and
# the 478-point face mesh), Apache-2.0, trained by Google on consented smartphone images (the
# model cards state it, docs/model-licenses.md). They are fetched only when a face job runs and
# are subject to the same HTTPS, size, hash, partial-download and atomic-install policy as
# restoration models. The URL carries the bundle's version (`1`), which Google does not rewrite.
FACE_DETECTOR_MODEL = CatalogModel(
    model_id="face_landmarker_bundle",
    name="Face Landmarker bundle",
    filename="face_landmarker.task",
    stage="face_recovery",
    description="Small CPU face detector and landmarks that find and align the faces to restore.",
    size_bytes=3_758_596,
    sha256="64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
    download_url=(
        "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/"
        "float16/1/face_landmarker.task"
    ),
    architecture="BlazeFace + FaceMesh",
    native_scale=1,
    purposes=(ModelPurpose.FACE,),
    quality_tier=QualityTier.STANDARD,
    speed_tier=SpeedTier.FAST,
    recommended_halo=0,
    source_url="https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker",
    license_name="Apache-2.0",
    author="Google · MediaPipe",
    memory_factor=0.1,
    time_factor=0.1,
    speed_factor=1.0,
    commercial_use_status="allowed",
)


# The text detector is infrastructure for the Text step, like the face detector: not a model the
# user picks, and fetched by the engine on the first job that finds text, through the same HTTPS,
# size, hash, partial-download and atomic-install policy as the catalog's models.
TEXT_DETECTOR_MODEL = CatalogModel(
    model_id="ppocrv4_text_detector",
    name="PP-OCRv4 Text Detector (mobile)",
    filename="ch_PP-OCRv4_det_infer.onnx",
    description="Small CPU detector that finds the lines of text in a photo for the Text step.",
    size_bytes=4_745_517,
    sha256="d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
    download_url=(
        "https://huggingface.co/SWHL/RapidOCR/resolve/"
        "1cfba2e90fc938db55889873735088de210cc173/PP-OCRv4/ch_PP-OCRv4_det_infer.onnx"
    ),
    architecture="DBNet",
    native_scale=1,
    purposes=(ModelPurpose.TEXT,),
    quality_tier=QualityTier.STANDARD,
    speed_tier=SpeedTier.FAST,
    recommended_halo=0,
    source_url="https://huggingface.co/SWHL/RapidOCR",
    license_name="Apache-2.0",
    author="PaddlePaddle Authors · RapidOCR",
    memory_factor=0.1,
    time_factor=0.1,
    speed_factor=1.0,
    commercial_use_status="allowed",
)

# The detectors the steps fetch for themselves (see `StepDefinition.downloads`): not models to
# pick, listed by id so the registry export can name them with their sizes.
STEP_DOWNLOADS: dict[str, CatalogModel] = {
    FACE_DETECTOR_MODEL.model_id: FACE_DETECTOR_MODEL,
    TEXT_DETECTOR_MODEL.model_id: TEXT_DETECTOR_MODEL,
}

# Release tag on HerRei/localsr-app-models holding LocalSR Faces and Photo Check v2 (`v1`).
UNSET_REVISION = "revision-not-set"
FACES_MODEL_REVISION = "v1"
# Release tag on HerRei/localsr-models for the <48 px original-pixel face checkpoint
# (faces2_small_main_best, NAFNet-w32, CC BY 4.0 with CommonCatalog + Open Images credits).
# Held at UNSET_REVISION until the <48 px badly-damaged faces blind test passes.
SMALL_FACES_MODEL_REVISION = UNSET_REVISION
HELD_SMALL_FACE_MODEL = CatalogModel(
    model_id="localsr_faces_small_x1",
    detail=ModelDetail.FAITHFUL,
    name="LocalSR Faces (Small)",
    filename="localsr_faces_small_x1.safetensors",
    stage="face_recovery",
    role="Restores small (<48 px eye distance) faces from pre-upscale pixels",
    description=(
        "Restores small faces (under 48 px between the eyes in the source photo) directly from "
        "the cleaned original pixels before upscaling, then pastes the high-frequency change onto "
        "the upscaled photo (NAFNet width 32, trained on CC BY, CC0 and public-domain photographs "
        "and Z-Image-Turbo synthetic faces with a DINOv2 token discriminator and 16 px tile loss)."
    ),
    size_bytes=68_510_212,
    sha256="24c231023a8827bceea17c0aff469059a29a5c9d2f5ff3573991b51e6b1856e6",
    download_url=(
        "https://github.com/HerRei/localsr-models/releases/download/"
        f"{SMALL_FACES_MODEL_REVISION}/localsr_faces_small_x1.safetensors"
    ),
    architecture="NAFNet",
    native_scale=1,
    purposes=(ModelPurpose.FACE_RECOVERY,),
    speed_tier=SpeedTier.MEDIUM,
    recommended_halo=0,
    source_url="https://github.com/HerRei/localsr-models",
    license_name="CC BY 4.0",
    author="Hermes Reisner",
    vram_estimate_mb=1500,
    preset_eligible=False,
    commercial_use_status="allowed",
)
SMALL_FACE_MODEL: CatalogModel | None = (
    HELD_SMALL_FACE_MODEL if SMALL_FACES_MODEL_REVISION != UNSET_REVISION else None
)
if SMALL_FACE_MODEL is not None:
    STEP_DOWNLOADS[SMALL_FACE_MODEL.model_id] = SMALL_FACE_MODEL
# Release tag on HerRei/localsr-app-models that will hold LocalSR Live ×2 (Labs). Not published
# yet: the coordinator uploads the folder prepared in lane 442 before the release.
LIVE_MODEL_REVISION = "v2"
LIVE_MODEL_ID = "localsr_live_x2_v1"
# The engine kind of the live video mode (core/live_video.py).
LIVE_ENGINE_KIND = "live_ane"
LIVE_TRAINING_CREDIT = (
    "Trained on frames from REDS (Nah et al., CC BY 4.0) and public-domain NTIA and NASA video"
)
# Release tag on HerRei/localsr-models holding Anime S and Illustration S (`v2`).
LOCALSR_MODELS_V2_RELEASE = "v2"
# Release tag on HerRei/localsr-models holding WinkyUpscaler 2 Fast and Detailed (`winky-v2.0`).
WINKY_MODELS_RELEASE = "winky-v2.0"
# Release tag on HerRei/localsr-models for Film S/M and Old Video S/M. While it is UNSET_REVISION
# (their blind-test gates are pending) the four stay out of MODEL_CATALOG (`HELD_VINTAGE_MODELS`),
# and Film and Old video content use the photo models.
LOCALSR_VINTAGE_MODELS_RELEASE = UNSET_REVISION


MODEL_CATALOG = (
    CatalogModel(
        model_id="hat_s_x4",
        detail=ModelDetail.FAITHFUL,
        family="hat",
        variant="Small",
        role="Clean photos, on laptops and small GPUs",
        stage="upscale",
        name="HAT-S ×4 — Slim",
        filename="HAT-S_SRx4.pth",
        description=(
            "The lightest official HAT variant. Fits laptops and smaller GPUs, but takes about "
            "seven times as long as Real-ESRGAN ×4."
        ),
        size_bytes=81_089_561,
        sha256="a92f81bd2c0c1aaa371a6e4d6cac69e749fde2e36196885ee47a4a3667542c9a",
        download_url=f"{CATALOG_BASE_URL}/HAT-S_SRx4.pth?download=true",
        architecture="HAT",
        native_scale=4,
        purposes=(ModelPurpose.GENERAL, ModelPurpose.PHOTO),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=16,
        author="XPixel Group",
        memory_factor=0.65,
        time_factor=0.65,
        speed_factor=0.65,
        relative_time=7.4,
        vram_estimate_mb=2000,
    ),
    CatalogModel(
        model_id="hat_l_x4_imagenet",
        detail=ModelDetail.FAITHFUL,
        family="hat",
        variant="Large",
        role="Clean photos, closest to the source",
        stage="upscale",
        name="HAT-L ×4 ImageNet — Large",
        filename="HAT-L_SRx4_ImageNet-pretrain.pth",
        description="The largest official HAT variant. Highest cost; intended for capable hardware.",
        size_bytes=165_774_123,
        sha256="5992bd38522f2b8faf11ea4bd8ee08de92465bb66892166576999afc36d60043",
        download_url=f"{CATALOG_BASE_URL}/HAT-L_SRx4_ImageNet-pretrain.pth?download=true",
        architecture="HAT",
        native_scale=4,
        purposes=(ModelPurpose.GENERAL, ModelPurpose.PHOTO),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.SLOW,
        recommended_halo=16,
        author="XPixel Group",
        memory_factor=1.8,
        time_factor=1.8,
        speed_factor=0.30,
        relative_time=19,
        vram_estimate_mb=6000,
    ),
    CatalogModel(
        model_id="denoise_realplksr_1x",
        role="Noisy photos",
        stage="restore",
        name="RealPLKSR Denoise — Slim",
        filename="1xDeNoise_realplksr_otf.pth",
        description="A denoising model trained on Nomosv2 to clean up noisy photos.",
        size_bytes=29_559_554,
        sha256="f4774fbe13ceaa9df390343c2baaa980061458ef27292fa6aca6740d87608a8e",
        download_url="https://github.com/Phhofm/models/releases/download/1xDeNoise_realplksr_otf/1xDeNoise_realplksr_otf.pth",
        architecture="RealPLKSR",
        native_scale=1,
        purposes=(ModelPurpose.DENOISE, ModelPurpose.PHOTO),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=8,
        shared_tile_statistics=True,
        source_url="https://github.com/Phhofm/models",
        license_name="CC BY 4.0",
        author="Philip Hofmann",
        memory_factor=0.38,
        time_factor=0.25,
        speed_factor=0.85,
        # Calibrated from PyTorch MPS wall time with shared_tile_statistics enabled (5 MP, halo=32).
        relative_time=14.0,
        vram_estimate_mb=1000,
    ),
    CatalogModel(
        model_id="nafnet_sidd_width64",
        detail=ModelDetail.FAITHFUL,
        role="Strong camera noise",
        stage="restore",
        name="NAFNet SIDD Width64 — Large",
        filename="NAFNet-SIDD-width64.pth",
        description=(
            "The official NAFNet Width64 checkpoint trained on real smartphone camera noise "
            "(SIDD). Can produce unstable output on other noise types and heavy JPEG compression; "
            "large download."
        ),
        size_bytes=464_154_961,
        sha256="cd685efaae01f7c4e9951f2deab05780079c8eb1e49ed664b72f6db04dabb445",
        download_url=(
            "https://huggingface.co/spaces/chuxiaojie/NAFNet/resolve/"
            "5964ed4955416df99210106b708e4a2df9e9eca0/"
            "NAFNet-SIDD-width64.pth?download=true"
        ),
        architecture="NAFNet",
        native_scale=1,
        purposes=(ModelPurpose.DENOISE, ModelPurpose.PHOTO),
        # Lower than SCUNet so Best noise picks scunet_color_real_psnr on every device:
        # GD-3 b1 and the 13 Dec real-photo check showed NAFNet SIDD blows up out of domain
        # and scores below SCUNet where it completes.
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/megvii-research/NAFNet",
        license_name="MIT",
        author="Liangyu Chen, Xiaojie Chu, Xiangyu Zhang, and Jian Sun",
        memory_factor=1.45,
        time_factor=1.25,
        speed_factor=0.50,
        relative_time=6.6,
        vram_estimate_mb=4000,
    ),
    CatalogModel(
        model_id="esrgan_hfa2k_x4",
        role="Anime and illustration; keeps fine lines",
        stage="upscale",
        name="ESRGAN 4x HFA2k — Best",
        filename="4xHFA2k.pth",
        description=(
            "23-block ESRGAN ×4 upscaler trained on high-frequency anime frames (HFA2k) with "
            "light JPEG and blur degradations. Keeps flat colours, paper whites, QR codes, and "
            "crisp line art."
        ),
        size_bytes=33_676_982,
        sha256="74fa66be8d316a7db40292e9c1dd13ffced8e838bd4351284dc0d7422e1a0743",
        download_url="https://github.com/Phhofm/models/releases/download/4xHFA2k/4xHFA2k.pth",
        architecture="ESRGAN",
        native_scale=4,
        purposes=(ModelPurpose.ILLUSTRATION, ModelPurpose.ANIME),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=16,
        source_url="https://github.com/Phhofm/models/releases/tag/4xHFA2k",
        license_name="CC BY 4.0",
        author="Philip Hofmann",
        memory_factor=1.05,
        time_factor=1.0,
        speed_factor=0.55,
        relative_time=2.8,
        vram_estimate_mb=1800,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="realplksr_hfa2k_anime_x4",
        role="Anime frames; can soften fine lines",
        stage="upscale",
        name="RealPLKSR 4x HFA2k — Anime",
        filename="4xHFA2k_ludvae_realplksr_dysample.pth",
        description=(
            "Experimental anime-frame upscaler. It can soften fine lines and screentones, "
            "darken white paper, and reduce colour saturation."
        ),
        size_bytes=29_715_988,
        sha256="c6e44af18fd3159787b0dbf81d432a6c1ba12c736fc1184b107ed091e49e327c",
        download_url=(
            "https://github.com/Phhofm/models/releases/download/"
            "4xHFA2k_ludvae_realplksr_dysample/4xHFA2k_ludvae_realplksr_dysample.pth"
        ),
        architecture="RealPLKSR",
        native_scale=4,
        purposes=(ModelPurpose.ILLUSTRATION, ModelPurpose.ANIME),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=16,
        source_url="https://huggingface.co/Phips/4xHFA2k_ludvae_realplksr_dysample",
        license_name="CC BY 4.0",
        author="Philip Hofmann",
        memory_factor=0.88,
        time_factor=0.85,
        speed_factor=0.85,
        relative_time=2,
        vram_estimate_mb=800,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="localsr_quick_x4_v1",
        family="localsr_photo",
        variant="Small",
        role="Everyday photos, also without a GPU",
        stage="upscale",
        name="LocalSR Photo S",
        filename="4xLocalSRPhoto_PULSE-64x8.safetensors",
        description="Compact ×4 photo upscaler (PULSE, 0.62M parameters) trained on CC0 photos.",
        size_bytes=2_479_984,
        sha256="73e4b540753cbe8ba2897cef2c6c3e8e51436835fa6c67217a997c3e1b13ea17",
        download_url=(
            "https://github.com/HerRei/localsr-models/releases/download/v1/"
            "4xLocalSRPhoto_PULSE-64x8.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.50,
        time_factor=0.35,
        speed_factor=0.98,
        relative_time=0.075,
        vram_estimate_mb=500,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="localsr_best_x4_v1",
        family="localsr_photo",
        variant="Medium",
        role="Detailed photos and soft camera shots",
        stage="upscale",
        name="LocalSR Photo M",
        filename="4xLocalSRPhoto_PULSE-96x12.safetensors",
        description=(
            "×4 photo upscaler (PULSE, 2.03M parameters) trained on CC0 photos including a "
            "camera lens-blur regime."
        ),
        size_bytes=8_142_848,
        sha256="5446207377284658a3c306dd5eac0aa2662f4f9344ee10f59ea3ab4ec67c18c1",
        download_url=(
            "https://github.com/HerRei/localsr-models/releases/download/v1/"
            "4xLocalSRPhoto_PULSE-96x12.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.65,
        time_factor=0.55,
        speed_factor=0.88,
        relative_time=0.12,
        vram_estimate_mb=700,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="localsr_anime_x4_v1",
        family="localsr_anime",
        role="Anime, cel animation, and cartoons",
        stage="upscale",
        name="LocalSR Anime S",
        filename="4xLocalSRAnime_PULSE-64x8.safetensors",
        description=(
            "Compact ×4 anime upscaler (PULSE, 0.62M parameters) trained on licence-clean "
            "CC0, public domain, and CC BY animation frames and line art."
        ),
        size_bytes=2_480_144,
        sha256="ed1e2362b26ac17daa45fcf38b4dbe6681140692eace712e0a0e32debc62212a",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{LOCALSR_MODELS_V2_RELEASE}/4xLocalSRAnime_PULSE-64x8.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.ANIME,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.50,
        time_factor=0.35,
        speed_factor=0.98,
        relative_time=0.075,
        vram_estimate_mb=500,
        commercial_use_status="allowed",
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="localsr_illustration_x4_v1",
        family="localsr_illustration",
        role="Illustrations, vector art, and prints",
        stage="upscale",
        name="LocalSR Illustration S",
        filename="4xLocalSRIllustration_PULSE-64x8.safetensors",
        description=(
            "Compact ×4 illustration upscaler (PULSE, 0.62M parameters) trained only on CC0 "
            "and public-domain illustrations, prints, and vector art. Keeps flat colours and "
            "crisp linework."
        ),
        size_bytes=2_480_120,
        sha256="841e1355950dee94b32d2bd1eb1d43e424f95f14ab4ce368987a6114b2d3630a",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{LOCALSR_MODELS_V2_RELEASE}/4xLocalSRIllustration_PULSE-64x8.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.ILLUSTRATION,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.50,
        time_factor=0.35,
        speed_factor=0.98,
        relative_time=0.075,
        vram_estimate_mb=500,
        commercial_use_status="allowed",
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="span_photo_x4",
        role="Everyday photos (older; replaced by Photo S)",
        stage="upscale",
        name="SPAN 4x NomosUni — Quick",
        filename="4xNomosUni_span_multijpg.pth",
        description=(
            "Ultra-lightweight SPAN photo upscaler. Quick used it before LocalSR Photo S."
        ),
        size_bytes=4_546_346,
        sha256="3a9037c36de90e7825c030176c8e193dfd7897ef4b5df91b8bdc59ffb6ab65ca",
        download_url=(
            "https://github.com/Phhofm/models/releases/download/"
            "4xNomosUni_span_multijpg/4xNomosUni_span_multijpg.pth"
        ),
        architecture="SPAN",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO, ModelPurpose.GENERAL),
        quality_tier=QualityTier.FAST,
        speed_tier=SpeedTier.FAST,
        recommended_halo=16,
        source_url="https://github.com/Phhofm/models",
        license_name="CC BY 4.0",
        author="Philip Hofmann",
        memory_factor=0.92,
        time_factor=0.96,
        speed_factor=0.96,
        relative_time=0.086,
        vram_estimate_mb=500,
    ),
    CatalogModel(
        model_id="realplksr_nomoswebphoto_x4",
        role="Photo detail, also from compressed JPEGs",
        stage="upscale",
        name="RealPLKSR 4x NomosWebPhoto — Best",
        filename="4xNomosWebPhoto_RealPLKSR.pth",
        description=(
            "High-fidelity RealPLKSR photo upscaler. The Best preset uses it on graphics cards and Macs."
        ),
        size_bytes=29_683_482,
        sha256="a9db66c9b674c6a5025b6ef3bee71a57c33b8605d8a2de0980470f89002efbbe",
        download_url=(
            "https://github.com/Phhofm/models/releases/download/"
            "4xNomosWebPhoto_RealPLKSR/4xNomosWebPhoto_RealPLKSR.pth"
        ),
        architecture="RealPLKSR",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO, ModelPurpose.GENERAL),
        quality_tier=QualityTier.ULTRA,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=16,
        source_url="https://huggingface.co/Phips/4xNomosWebPhoto_RealPLKSR",
        license_name="CC BY 4.0",
        author="Philip Hofmann",
        memory_factor=0.80,
        time_factor=0.70,
        speed_factor=0.70,
        relative_time=0.6,
        vram_estimate_mb=1200,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="realesrgan_x2plus",
        role="Photos at 2×, for modest enlargements",
        stage="upscale",
        name="Real-ESRGAN ×2 — Compact",
        filename="RealESRGAN_x2plus.pth",
        description=(
            "Official native 2× Real-ESRGAN checkpoint for general photos. It avoids the "
            "extra downsampling required by 4× checkpoints when a true 2× result is wanted."
        ),
        size_bytes=67_061_725,
        sha256="49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb",
        download_url=(
            "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth"
        ),
        architecture="RealESRGAN",
        native_scale=2,
        purposes=(ModelPurpose.PHOTO, ModelPurpose.GENERAL),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=16,
        source_url="https://github.com/xinntao/Real-ESRGAN",
        license_name="BSD-3-Clause",
        author="Xintao Wang et al.",
        memory_factor=1.05,
        time_factor=1.0,
        speed_factor=0.55,
        relative_time=1.2,
        vram_estimate_mb=1800,
    ),
    CatalogModel(
        model_id="fbcnn_color",
        detail=ModelDetail.FAITHFUL,
        role="JPEG blocks, before enlarging",
        stage="deblock",
        name="FBCNN Color — JPEG Restoration",
        filename="fbcnn_color.pth",
        description=(
            "Official blind JPEG artifact-removal checkpoint. This is a 1× restoration model, "
            "not a super-resolution model, and can be chained before upscaling."
        ),
        size_bytes=287_755_111,
        sha256="8b0e4ef23d59cf7ac934a342cb31a17619e4fa4a0b3374a9d78c5174312387e8",
        download_url=(
            "https://github.com/jiaxi-jiang/FBCNN/releases/download/v1.0/fbcnn_color.pth"
        ),
        architecture="FBCNN",
        native_scale=1,
        purposes=(ModelPurpose.RESTORATION, ModelPurpose.PHOTO),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/jiaxi-jiang/FBCNN",
        license_name="Apache-2.0",
        author="Jiaxi Jiang et al.",
        memory_factor=1.25,
        time_factor=1.15,
        speed_factor=0.45,
        relative_time=3,
        # RX 9060 XT, app worker FP32 256 px tiles: 0.5 GiB allocated.
        # Lane 135 CPU probe: 919 MiB RSS. Keep a 1500 MiB allowance.
        vram_estimate_mb=1500,
    ),
    CatalogModel(
        model_id="nafnet_gopro_deblur",
        detail=ModelDetail.FAITHFUL,
        role="Straight motion blur",
        stage="restore",
        name="NAFNet GoPro Deblur",
        filename="NAFNet-GoPro-width64.pth",
        description=(
            "Single-image camera motion deblurring model for straight motion streaks. Use only "
            "on blurred photos: on sharp or merely soft photos it can soften detail or refuse "
            "the image."
        ),
        size_bytes=271_778_961,
        sha256="329d3ab4077b8d6b7ff61de376e483714667960bf85be027bf4335cda701196f",
        download_url=(
            "https://huggingface.co/mikestealth/nafnet-models/resolve/"
            "9526c38b626f6e8ca0c02e4a282859ac84d240a2/"
            "NAFNet-GoPro-width64.pth?download=true"
        ),
        architecture="NAFNet",
        native_scale=1,
        purposes=(ModelPurpose.DEBLUR, ModelPurpose.RESTORATION, ModelPurpose.PHOTO),
        # Best/default blur model (GD-3 blur benchmark: motion 9 px LPIPS 0.221 vs REDS 0.320).
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/megvii-research/NAFNet",
        license_name="MIT",
        author="Liangyu Chen et al. / megvii-research",
        memory_factor=0.75,
        time_factor=0.65,
        speed_factor=0.65,
        relative_time=6.9,
        vram_estimate_mb=1500,
    ),
    CatalogModel(
        model_id="nafnet_reds_deblur",
        detail=ModelDetail.FAITHFUL,
        role="Strong defocus",
        stage="restore",
        name="NAFNet REDS Deblur",
        filename="NAFNet-REDS-width64.pth",
        description=(
            "Single-image deblurring model for strong defocus. Leaves motion blur largely soft, "
            "and on sharp or merely soft photos it can soften detail, leave tile seams, or refuse "
            "the image."
        ),
        size_bytes=271_756_689,
        sha256="175fe8b3cdf3abedfbc87769779c3d9f491e05bb2e73ea9d627883f90a4b2df3",
        download_url=(
            "https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/"
            "nafnet_deblur/v1/NAFNet-REDS-width64.pth"
        ),
        architecture="NAFNet",
        native_scale=1,
        purposes=(ModelPurpose.DEBLUR, ModelPurpose.RESTORATION, ModelPurpose.PHOTO),
        # Specialist for strong defocus (defocus r=6 is its only win in GD-3); kept selectable
        # in the library and Blur picker without presets choosing it automatically.
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/megvii-research/NAFNet",
        license_name="MIT",
        author="Liangyu Chen et al. / megvii-research",
        memory_factor=0.75,
        time_factor=0.65,
        speed_factor=0.65,
        relative_time=0.0,
        vram_estimate_mb=1500,
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="realesrgan_x4plus",
        role="Mixed damage; smoother on fine texture",
        stage="upscale",
        name="Real-ESRGAN ×4 — Classic",
        filename="RealESRGAN_x4plus.pth",
        description=(
            "Official Real-ESRGAN ×4 checkpoint trained on synthetic real-world degradations. "
            "Robust on photos with unknown blur, noise and compression; smoother than the "
            "RealPLKSR Best model on fine texture."
        ),
        size_bytes=67_040_989,
        sha256="4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1",
        download_url=(
            "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth"
        ),
        architecture="RealESRGAN",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO, ModelPurpose.GENERAL),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=16,
        source_url="https://github.com/xinntao/Real-ESRGAN",
        license_name="BSD-3-Clause",
        author="Xintao Wang et al.",
        memory_factor=1.05,
        time_factor=1.0,
        speed_factor=0.55,
        relative_time=1,
        vram_estimate_mb=1800,
    ),
    CatalogModel(
        model_id="realesrgan_x4plus_anime_6b",
        role="Anime and line art; clean, flat colour",
        stage="upscale",
        name="Real-ESRGAN ×4 Anime — Fast",
        filename="RealESRGAN_x4plus_anime_6B.pth",
        description=(
            "Official compact Real-ESRGAN ×4 checkpoint for anime and illustration: six RRDB "
            "blocks and about the speed of Real-ESRGAN ×4, while keeping line art crisp."
        ),
        size_bytes=17_938_799,
        sha256="f872d837d3c90ed2e05227bed711af5671a6fd1c9f7d7e91c911a61f155e99da",
        download_url=(
            "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.2.4/"
            "RealESRGAN_x4plus_anime_6B.pth"
        ),
        architecture="RealESRGAN",
        native_scale=4,
        purposes=(ModelPurpose.ILLUSTRATION, ModelPurpose.ANIME),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=16,
        source_url="https://github.com/xinntao/Real-ESRGAN",
        license_name="BSD-3-Clause",
        author="Xintao Wang et al.",
        memory_factor=0.6,
        time_factor=0.45,
        speed_factor=0.9,
        relative_time=1.2,
        vram_estimate_mb=900,
    ),
    CatalogModel(
        model_id="swinir_m_real_x4_gan",
        role="Photos with mixed blur and compression",
        stage="upscale",
        name="SwinIR ×4 Real — Transformer",
        filename="003_realSR_BSRGAN_DFO_s64w8_SwinIR-M_x4_GAN.pth",
        description=(
            "Official SwinIR-M real-world ×4 checkpoint (BSRGAN degradation, GAN fine-tuned). "
            "A well-understood transformer between SPAN and HAT in cost; strong on real "
            "photographs with mixed blur and compression."
        ),
        size_bytes=67_129_861,
        sha256="b9afb61e65e04eb7f8aba5095d070bbe9af28df76acd0c9405aeb33b814bcfc6",
        download_url=(
            "https://github.com/JingyunLiang/SwinIR/releases/download/v0.0/"
            "003_realSR_BSRGAN_DFO_s64w8_SwinIR-M_x4_GAN.pth"
        ),
        architecture="SwinIR",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO, ModelPurpose.GENERAL),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=16,
        source_url="https://github.com/JingyunLiang/SwinIR",
        license_name="Apache-2.0",
        author="Jingyun Liang et al.",
        memory_factor=1.2,
        time_factor=1.3,
        speed_factor=0.45,
        relative_time=5.2,
        vram_estimate_mb=2500,
    ),
    CatalogModel(
        model_id="scunet_color_real_psnr",
        detail=ModelDetail.FAITHFUL,
        role="Camera and digital noise",
        stage="restore",
        name="SCUNet Color — Blind Denoise",
        filename="scunet_color_real_psnr.pth",
        description=(
            "Official SCUNet colour checkpoint for blind real-image denoising. Medium strength "
            "keeps fine texture on light and moderate noise; use Full for heavy noise, and use "
            "the JPEG fix instead for JPEG blocks."
        ),
        size_bytes=71_982_841,
        sha256="fa78899ba2caec9d235a900e91d96c689da71c42029230c2028b00f09f809c2e",
        download_url=(
            "https://github.com/cszn/KAIR/releases/download/v1.0/scunet_color_real_psnr.pth"
        ),
        architecture="SCUNet",
        native_scale=1,
        purposes=(ModelPurpose.DENOISE, ModelPurpose.PHOTO),
        # Best noise default on every device (GD-3 b1: +4.1-4.9 dB PSNR-Y on noise,
        # +1.5-3.4 dB on JPEG, lower LPIPS; won 6/7 runnable pairs in 13 Dec real-photo check).
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=16,
        source_url="https://github.com/cszn/SCUNet",
        license_name="Apache-2.0",
        author="Kai Zhang et al.",
        memory_factor=0.9,
        time_factor=0.8,
        speed_factor=0.7,
        relative_time=6.7,
        vram_estimate_mb=1500,
    ),
    CatalogModel(
        model_id="bhi_dat2_real_x4",
        role="Lettering, masonry and clean photos",
        stage="upscale",
        name="DAT2 ×4 BHI Real — Lettering and buildings",
        filename="4xBHI_dat2_real.pth",
        description=(
            "Philip Hofmann's DAT2 transformer trained on his BHI photo set. Sharpest on "
            "lettering, masonry and clean photos; foliage and fur can come out soft. Much "
            "slower than Best, so no preset picks it on its own."
        ),
        size_bytes=140_196_334,
        sha256="14d85e754935332e289d04ab9c29ca2ebaf33dcc8ead4a637d92fe3fbbaaa0b0",
        download_url=(
            "https://github.com/Phhofm/models/releases/download/4xBHI_dat2_real/4xBHI_dat2_real.pth"
        ),
        architecture="DAT",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.SLOW,
        recommended_halo=32,
        source_url="https://huggingface.co/Phips/4xBHI_dat2_real",
        license_name="CC BY 4.0",
        author="Philip Hofmann",
        memory_factor=2.0,
        # Measured 73 s per input megapixel on an M1 Pro (MPS baseline 38 s/MP).
        time_factor=1.9,
        speed_factor=0.10,
        relative_time=12,
        vram_estimate_mb=4000,
        commercial_use_status="allowed",
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="realwebphoto_v4_dat2_x4",
        role="Resized, compressed web and phone photos",
        stage="upscale",
        name="DAT2 ×4 RealWebPhoto v4 — Noisy photos",
        filename="4xRealWebPhoto_v4_dat2.pth",
        description=(
            "Philip Hofmann's DAT2 transformer trained for photos that were resized, compressed "
            "and noisy before upscaling. Much slower than Best, so no preset picks it on its own."
        ),
        size_bytes=140_299_118,
        sha256="9b82f8f60826e59b9d2e56a6e6ad9a842b84d57a9ec5ed7377bf120032b2c4c9",
        download_url=(
            "https://github.com/Phhofm/models/releases/download/"
            "4xRealWebPhoto_v4_dat2/4xRealWebPhoto_v4_dat2.pth"
        ),
        architecture="DAT",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.SLOW,
        recommended_halo=32,
        source_url="https://huggingface.co/Phips/4xRealWebPhoto_v4_dat2",
        license_name="CC BY 4.0",
        author="Philip Hofmann",
        memory_factor=2.0,
        # Measured 73 s per input megapixel on an M1 Pro (MPS baseline 38 s/MP).
        time_factor=1.9,
        speed_factor=0.10,
        relative_time=7.1,
        vram_estimate_mb=4000,
        commercial_use_status="allowed",
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="winky_v2_fast_x4",
        family="winky_v2",
        variant="Small",
        role="Everyday photos, portraits, and small text",
        stage="upscale",
        name="WinkyUpscaler V2 Fast",
        filename="WinkyUpscaler2-Fast_x4.safetensors",
        description=(
            "Compact ×4 photo upscaler (WinkyNet, 1.62M parameters) trained on PD12M CC0 and "
            "public-domain photos and OFL-rendered lettering."
        ),
        size_bytes=6_472_940,
        sha256="880dd0468dc697d01b96ba21b0956f4e19c5cf4b700640b698bdfc35bb89689f",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{WINKY_MODELS_RELEASE}/WinkyUpscaler2-Fast_x4.safetensors"
        ),
        architecture="WinkyNet",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO, ModelPurpose.GENERAL),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=32,
        source_url="https://github.com/zyromay/Winky",
        license_name="Apache-2.0",
        author="WinkyUpscaler 2 by Luca Castelli / getwinky.me",
        memory_factor=0.55,
        time_factor=0.06,
        speed_factor=0.96,
        relative_time=0.0,
        vram_estimate_mb=800,
        commercial_use_status="allowed",
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="winky_v2_detailed_x4",
        family="winky_v2",
        variant="Large",
        role="Detailed photos, portraits, and readable text",
        stage="upscale",
        name="WinkyUpscaler V2 Detailed",
        filename="WinkyUpscaler2-Detailed_x4.safetensors",
        description=(
            "×4 photo upscaler (WinkyNet, 10.21M parameters) trained on PD12M CC0 and "
            "public-domain photos and OFL-rendered lettering, with blur and compression "
            "degradations."
        ),
        size_bytes=40_866_972,
        sha256="fca51d75519d6b6650bdc26cc549805d29e6c6a1a63ad9909a53a052c814b231",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{WINKY_MODELS_RELEASE}/WinkyUpscaler2-Detailed_x4.safetensors"
        ),
        architecture="WinkyNet",
        native_scale=4,
        purposes=(ModelPurpose.PHOTO, ModelPurpose.GENERAL),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=48,
        source_url="https://github.com/zyromay/Winky",
        license_name="Apache-2.0",
        author="WinkyUpscaler 2 by Luca Castelli / getwinky.me",
        memory_factor=0.80,
        time_factor=0.30,
        speed_factor=0.82,
        relative_time=0.0,
        vram_estimate_mb=1200,
        commercial_use_status="allowed",
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="ddcolor_modelscope",
        detail=ModelDetail.GENERATIVE,
        role="Colour for black-and-white photos",
        stage="restore",
        name="DDColor — DDColor-L",
        filename="ddcolor_modelscope.pth",
        description=(
            "DDColor-L model for adding plausible colour to black-and-white photos. "
            "Trained on ImageNet; runs on the luminance channel at 512×512 and keeps "
            "the original detail. Use only on black-and-white or near-grey photos: it "
            "replaces any remaining colour in faded colour photos."
        ),
        size_bytes=911_914_869,
        sha256="d81711971ec59200da26d5e8a1afae8dd3778d495ea8ad7a7dadc769f403f7e7",
        download_url=(
            "https://huggingface.co/piddnad/ddcolor_modelscope/resolve/"
            "060f67494e31883a4b13cb27f889f3154847ada4/pytorch_model.bin?download=true"
        ),
        architecture="DDColor",
        native_scale=1,
        purposes=(ModelPurpose.COLORIZE, ModelPurpose.PHOTO),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=0,
        source_url="https://huggingface.co/piddnad/ddcolor_modelscope",
        license_name="Apache-2.0",
        author="Xiaoyang Kang et al. · DDColor",
        memory_factor=1.1,
        time_factor=0.75,
        speed_factor=0.55,
        vram_estimate_mb=2000,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="birefnet_general",
        name="BiRefNet",
        role="Removes the background of a photo",
        stage="background",
        filename="birefnet_general.safetensors",
        description="General-purpose photo background removal.",
        size_bytes=444_473_596,
        sha256="9ab37426bf4de0567af6b5d21b16151357149139362e6e8992021b8ce356a154",
        download_url=(
            "https://huggingface.co/ZhengPeng7/BiRefNet/resolve/"
            "e2bf8e4460fc8fa32bba5ea4d94b3233d367b0e4/model.safetensors"
        ),
        architecture="BiRefNet",
        native_scale=1,
        purposes=(ModelPurpose.BACKGROUND,),
        recommended_halo=0,
        source_url="https://huggingface.co/ZhengPeng7/BiRefNet",
        license_name="MIT",
        author="ZhengPeng et al.",
        # RX 9060 XT, app worker peak 3.0–4.6 GiB at 1–12 MP.
        vram_estimate_mb=5500,
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="migan",
        detail=ModelDetail.GENERATIVE,
        name="MI-GAN",
        role="Fills wider marks in Dust & scratches",
        stage="inpaint",
        filename="migan_pipeline_v2.onnx",
        description=(
            "Fills the wider marks you paint in Dust & scratches by continuing what is around "
            "them. Thin marks are filled without it."
        ),
        size_bytes=28_079_181,
        sha256="6f1f3530a1a2324b19752018ce756088b07973cda8d7d890034ace5c8a48c40b",
        download_url=(
            "https://huggingface.co/andraniksargsyan/migan/resolve/"
            "1538c135034b8cfe7a8472f34d09c8a5a45b17a7/migan_pipeline_v2.onnx"
        ),
        architecture="MI-GAN",
        native_scale=1,
        purposes=(ModelPurpose.INPAINT,),
        speed_tier=SpeedTier.FAST,
        recommended_halo=0,
        source_url="https://huggingface.co/andraniksargsyan/migan",
        license_name="MIT",
        author="Andranik Sargsyan et al. · Picsart AI Research",
        # The 512 px ONNX CPU path peaked at 0.9 GB before arena tuning;
        # whole 24 MP repair about 1.1 GB. Allow 1500 MiB.
        vram_estimate_mb=1500,
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="cidnet_lowlight",
        name="HVI-CIDNet",
        role="Brightens dark photos in Low light",
        stage="lowlight",
        filename="cidnet_lowlight.safetensors",
        description=(
            "Brightens photos taken in too little light, for the Low light fix. It looks at a "
            "reduced copy of the whole photo and carries brightness and colour back to full "
            "size. Needs 6 GB of graphics memory on CUDA or ROCm (lighter analysis under "
            "8 GB); on a Mac, 16 GB of memory or more."
        ),
        size_bytes=7_920_332,
        sha256="2291407125e809cc9c0614cc2d010d21d309a66eb3da33e1ee2386a68fa05894",
        # Fediory/HVI-CIDNet-Generalization, the weights trained for unseen scenes; the model
        # card and the code repository (github.com/Fediory/HVI-CIDNet) are MIT.
        download_url=(
            "https://huggingface.co/Fediory/HVI-CIDNet-Generalization/resolve/"
            "51481ef2546f870060c43eb6d6525399f5b3d2d3/model.safetensors"
        ),
        architecture="HVI-CIDNet",
        native_scale=1,
        purposes=(ModelPurpose.LOWLIGHT,),
        speed_tier=SpeedTier.FAST,
        recommended_halo=0,
        source_url="https://huggingface.co/Fediory/HVI-CIDNet-Generalization",
        license_name="MIT",
        author="Qingsen Yan, Yixu Feng et al. · HVI-CIDNet",
        # The device memory the lighter analysis (1333 x 1000 pixels, the same count for any
        # shape of photo) needs. Measured at 12 MP (4:3) on an M1 Pro: it ran with a Metal
        # allocator cap of 4.5 GiB and failed at 4.4. The engine lets a job use 62 % of the Apple
        # GPU's recommended working set, which is what a device reports as its total, so the
        # total must be 4.5 / 0.62 = 7.3 GiB: a Mac with 16 GB passes, an 8 GB Mac (5.3 GiB)
        # does not. Where the model runs on the CPU, the window checks the system memory
        # instead (`LOWLIGHT_CPU_MEMORY` in fixRows.ts).
        vram_estimate_mb=7450,
        preset_eligible=False,
    ),
    # LocalSR's own face model (faces_a_nafnet32_s1: NAFNet width 32, 17,111,907 parameters,
    # 40,000 training steps on public-domain portraits of long-dead sitters and Z-Image-Turbo
    # Apache-2.0 synthetic faces), published in HerRei/localsr-app-models release v1 under
    # PolyForm-Shield-1.0.0.
    CatalogModel(
        model_id="localsr_faces_x1",
        detail=ModelDetail.GENERATIVE,
        name="LocalSR Faces",
        filename="localsr_faces_x1.safetensors",
        description=(
            "Restores the faces of a photo for the Faces step (NAFNet width 32, trained on "
            "public-domain portraits and Z-Image-Turbo synthetic faces). It looks at each face "
            "on its own, aligned in a 512 px square, and its change is pasted back with the "
            "strength you set."
        ),
        size_bytes=68_510_420,
        sha256="bd27f3bc34bd04a9b8b15435e4530947aa201ac8481cd131f0696ec71b689527",
        download_url=(
            "https://github.com/HerRei/localsr-app-models/releases/download/"
            f"{FACES_MODEL_REVISION}/localsr_faces_x1.safetensors"
        ),
        architecture="NAFNet",
        native_scale=1,
        purposes=(ModelPurpose.FACE_RECOVERY,),
        stage="face_recovery",
        role="Restores faces in the Faces step",
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=0,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        # Peak driver memory on an Apple M1 Pro GPU, fp32, 512 px crops in batches of 4
        # (the engine's batch off Core ML): 3,171 MiB (3.33 GB); one crop at a time 1,123 MiB
        # (1.18 GB). Median MPS fp32 time: 0.25 s (batch 1), 0.83 s (batch 4) (2026-12-02).
        # Tight GPUs use single-crop batches; allow 1500 MiB above the measured 1123 MiB.
        vram_estimate_mb=1500,
        preset_eligible=False,
        commercial_use_status="allowed",
    ),
    # RAW denoise (Labs): RawForge's TreeNet denoisers from its onnx_v1.0.0 release, used
    # straight from the author's release. The author confirmed in writing that MIT covers
    # exactly these two files (rymuelle/RawForge#15, 2026-11-08); the training data and its
    # open share-alike question are in docs/model-licenses.md.
    CatalogModel(
        model_id="rawdenoise_treenet",
        detail=ModelDetail.FAITHFUL,
        name="TreeNet",
        role="Cleans noise in the RAW data of Bayer cameras",
        stage="rawdenoise",
        filename="treenet_denoise.onnx",
        description=(
            "The TreeNet denoiser for the RAW noise step: it cleans the sensor data of a camera RAW "
            "file before the photo is developed, and keeps more shadow and fine detail than "
            f"denoising the developed picture. Quick and Best both use it. {_RAWFORGE_CREDIT}."
        ),
        size_bytes=10_073_980,
        sha256="76a07047a33dba3fa27330cec483b43bb57ecb1c1f10db8d979355ce110e34c9",
        # RawForge's release asset ShadowWeightedL1.onnx (TreeNetDenoise in its registry).
        download_url=_RAWFORGE_ONNX + "ShadowWeightedL1.onnx",
        architecture="TreeNet",
        native_scale=1,
        purposes=(ModelPurpose.RAWDENOISE,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url=_RAWFORGE_URL,
        license_name="MIT",
        author=_RAWFORGE_AUTHOR,
        # Lane 36: 1240 MiB peak RSS at 24.2 MP; allow 1600 MiB.
        vram_estimate_mb=1600,
        preset_eligible=False,
    ),
    CatalogModel(
        model_id="rawdenoise_treenet_xtrans",
        detail=ModelDetail.FAITHFUL,
        name="TreeNet X-Trans",
        role="Cleans noise in the RAW data of Fujifilm X-Trans cameras",
        stage="rawdenoise",
        filename="treenet_denoise_xtrans.onnx",
        description=(
            "The TreeNet denoiser for Fujifilm X-Trans RAW files, which the RAW noise step uses for "
            f"them in place of the Bayer model. {_RAWFORGE_CREDIT}."
        ),
        size_bytes=9_996_092,
        sha256="51c47cfcda0170ebb8d83ee76b92748016cb81a85ab811ab92af1cd0e1a20f55",
        # The release asset xtrans_fixed_exposure_no_conditioning_400.onnx (TreeNetDenoiseXTrans).
        download_url=_RAWFORGE_ONNX + "xtrans_fixed_exposure_no_conditioning_400.onnx",
        architecture="TreeNet",
        native_scale=1,
        purposes=(ModelPurpose.RAWDENOISE,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url=_RAWFORGE_URL,
        license_name="MIT",
        author=_RAWFORGE_AUTHOR,
        # Lane 36: 904 MiB peak RSS on X-Trans; allow 1400 MiB.
        vram_estimate_mb=1400,
        preset_eligible=False,
    ),
)

# Candidate N of the photo check (docs/design/autopilot.md, 5.3 and 5.4): LocalSR's Diagnosis v2
# network (1.71M parameters, 6,958,397 bytes, NoisePhysicsBranch + PhaseBranch + 2-layer cross-crop
# attention), trained on CC0 native-resolution photos with ISP noise and JPEG/WebP/HEIC/AVIF codecs,
# calibrated in diagnosis_calibration.json and published in HerRei/localsr-app-models release v1.
PENDING_DIAGNOSIS_MODEL = CatalogModel(
    model_id="localsr_diagnosis_v2",
    name="LocalSR Photo Check v2",
    role="Finds clear compression damage and noise for Suggestions",
    stage="diagnosis",
    filename="localsr_diagnosis_v2.onnx",
    description=(
        "Looks at nine regions of a photo together, at 1:1 pixels, to score sensor noise and "
        "JPEG/WebP/HEIC/AVIF compression damage for Suggestions (trained on CC0 photos). "
        "Runs on the CPU in well under a second."
    ),
    size_bytes=6_958_397,
    sha256="6dc4be40432b1f9f165e893b3f3981bdd5571f092225330e9e983ac3663f4d69",
    download_url=(
        "https://github.com/HerRei/localsr-app-models/releases/download/v1/"
        "localsr_diagnosis_v2.onnx"
    ),
    architecture="LocalSR Diagnosis v2",
    native_scale=1,
    purposes=(ModelPurpose.DIAGNOSIS,),
    speed_tier=SpeedTier.FAST,
    recommended_halo=0,
    source_url="https://github.com/HerRei/localsr-app-models",
    license_name="PolyForm-Shield-1.0.0",
    author="Hermes Reisner",
    # Lane 44: 522 MB peak for the CPU photo check; allow 768 MiB.
    vram_estimate_mb=768,
    preset_eligible=False,
)


def released_diagnosis_models(
    candidates: tuple[CatalogModel, ...] = (PENDING_DIAGNOSIS_MODEL,),
) -> tuple[CatalogModel, ...]:
    """The check models whose file is published: a pinned size, SHA-256 and address."""
    return tuple(
        model
        for model in candidates
        if model.size_bytes > 0 and len(model.sha256) == 64 and model.download_url
    )


MODEL_CATALOG = MODEL_CATALOG + released_diagnosis_models()

# Film S/M and Old Video S/M: offered once LOCALSR_VINTAGE_MODELS_RELEASE names their release.
HELD_VINTAGE_MODELS: tuple[CatalogModel, ...] = (
    CatalogModel(
        model_id="localsr_film_x4_v1",
        family="localsr_film",
        variant="Small",
        role="8 mm / 16 mm / 35 mm film scans and stills",
        stage="upscale",
        name="LocalSR Film S",
        filename="4xLocalSRFilm_PULSE-64x8.safetensors",
        description=(
            "Compact ×4 film upscaler (PULSE, 0.62M parameters) trained only on CC0 photographs "
            "with analog film grain, gate weave, halation, and scan degradations."
        ),
        size_bytes=2_479_984,
        sha256="6a0a4145cf8fc4019f00b66fa5d652cec2183cdaf025ea4172375167b944308b",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{LOCALSR_VINTAGE_MODELS_RELEASE}/4xLocalSRFilm_PULSE-64x8.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.FILM,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.50,
        time_factor=0.35,
        speed_factor=0.98,
        relative_time=0.0,
        vram_estimate_mb=500,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="localsr_film_m_x4_v1",
        family="localsr_film",
        variant="Medium",
        role="Detailed film stills and 16 mm / 35 mm transfers",
        stage="upscale",
        name="LocalSR Film M",
        filename="4xLocalSRFilm_PULSE-96x12.safetensors",
        description=(
            "×4 film upscaler (PULSE, 2.03M parameters) trained only on CC0 photographs with "
            "soft lens, emulsion grain, and low-resolution scan regimes."
        ),
        size_bytes=8_142_824,
        sha256="787244c8102a71bfd7100b3f0a3273cdcccdabb73a8f97ffd6ea5264775c12ec",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{LOCALSR_VINTAGE_MODELS_RELEASE}/4xLocalSRFilm_PULSE-96x12.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.FILM,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.65,
        time_factor=0.55,
        speed_factor=0.88,
        relative_time=0.0,
        vram_estimate_mb=700,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="localsr_old_video_x4_v1",
        family="localsr_old_video",
        variant="Small",
        role="VHS, DV, DVD, and early digital camcorders",
        stage="upscale",
        name="LocalSR Old Video S",
        filename="4xLocalSROldVideo_PULSE-64x8.safetensors",
        description=(
            "Compact ×4 old-video upscaler (PULSE, 0.62M parameters) trained only on CC0 "
            "photographs with DVD/DV/camcorder ringing, chroma subsampling, and block "
            "degradations."
        ),
        size_bytes=2_480_016,
        sha256="decd03429f6993dc746f7ab1a4db0089f6642de14482ba59739742ae10fa0ea1",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{LOCALSR_VINTAGE_MODELS_RELEASE}/4xLocalSROldVideo_PULSE-64x8.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.OLD_VIDEO,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.50,
        time_factor=0.35,
        speed_factor=0.98,
        relative_time=0.0,
        vram_estimate_mb=500,
        commercial_use_status="allowed",
    ),
    CatalogModel(
        model_id="localsr_old_video_m_x4_v1",
        family="localsr_old_video",
        variant="Medium",
        role="Detailed VHS, DV, and standard-definition transfers",
        stage="upscale",
        name="LocalSR Old Video M",
        filename="4xLocalSROldVideo_PULSE-96x12.safetensors",
        description=(
            "×4 old-video upscaler (PULSE, 2.03M parameters) trained only on CC0 photographs "
            "with standard-definition broadcast, DV, and camcorder compression regimes."
        ),
        size_bytes=8_142_856,
        sha256="f3a6c907a5db96b94a91f0135efa8885b104e4ddc708e0d18a5c87e79a0f8250",
        download_url=(
            f"https://github.com/HerRei/localsr-models/releases/download/"
            f"{LOCALSR_VINTAGE_MODELS_RELEASE}/4xLocalSROldVideo_PULSE-96x12.safetensors"
        ),
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.OLD_VIDEO,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-models",
        license_name="CC BY 4.0",
        author="Hermes Reisner",
        memory_factor=0.65,
        time_factor=0.55,
        speed_factor=0.88,
        relative_time=0.0,
        vram_estimate_mb=700,
        commercial_use_status="allowed",
    ),
)
if LOCALSR_VINTAGE_MODELS_RELEASE != UNSET_REVISION:
    MODEL_CATALOG = MODEL_CATALOG + HELD_VINTAGE_MODELS

# Planned 0.8.0 models shown in the model library as "coming soon" before weights pass blind
# tests. They have no download URL, SHA-256, or file size yet, are never selectable by presets or
# runnable by normal jobs, and can only be exercised by developers via LOCALSR_DEV_STANDIN_<ID>.
COMING_SOON_MODELS: tuple[CatalogModel, ...] = (
    CatalogModel(
        model_id="localsr_dust_v3",
        detail=ModelDetail.GENERATIVE,
        name="LocalSR Dust v3",
        filename="",
        role="Finds and fills dust and scratches on film and prints",
        stage="inpaint",
        description=(
            "1× dust and scratch detector and fill model (planned U-Net / DINOv2-Dust) for "
            "Dust & scratches. Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="U-Net / DINOv2-Dust",
        native_scale=1,
        purposes=(ModelPurpose.INPAINT,),
        recommended_halo=0,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_text_v3",
        name="LocalSR Text v3",
        filename="",
        role="Restores small and degraded text",
        stage="text",
        description=(
            "Text restoration model (planned PULSE / NAFNet-TextSR, 2×–4×) for the Text step. "
            "Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="PULSE / NAFNet-TextSR",
        native_scale=4,
        purposes=(ModelPurpose.TEXT,),
        recommended_halo=0,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_scans_s_x4_v1",
        family="localsr_scans",
        variant="Small",
        name="LocalSR Scans S",
        filename="",
        role="Printed scans, newspapers, and archival documents",
        stage="upscale",
        description=(
            "Compact ×4 scan upscaler (PULSE, 64 channels, 8 blocks) for printed documents, newspapers, and "
            "archival plates. Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.SCANS,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_scans_m_x4_v1",
        family="localsr_scans",
        variant="Medium",
        name="LocalSR Scans M",
        filename="",
        role="Detailed printed scans and archival plates",
        stage="upscale",
        description=(
            "×4 scan upscaler (PULSE, 96 channels, 12 blocks) for detailed printed documents and archival plates. "
            "Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="PULSE",
        native_scale=4,
        purposes=(ModelPurpose.SCANS,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_descreen_x1",
        name="LocalSR Descreen",
        filename="",
        role="Removes halftone dots and moire from printed scans",
        stage="restore",
        description=(
            "1× print-scan descreener (NAFNet-Descreen-DCT) for offset magazines, newspapers, "
            "rotogravure, and Ben-Day halftones. Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="NAFNet-Descreen-DCT",
        native_scale=1,
        purposes=(ModelPurpose.SCANS,),
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_colour_v2",
        detail=ModelDetail.GENERATIVE,
        name="LocalSR Colour v2",
        filename="",
        role="Planned colour model for black-and-white photos",
        stage="restore",
        description=(
            "1× colourisation model for black-and-white photos. Planned model; weights are not "
            "published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="DDColor",
        native_scale=1,
        purposes=(ModelPurpose.COLORIZE, ModelPurpose.PHOTO),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=0,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_face_realistic_x1",
        detail=ModelDetail.GENERATIVE,
        name="LocalSR Face Realistic",
        filename="",
        role="Realistic face restoration in the Faces step",
        stage="face_recovery",
        description=(
            "Realistic face restoration model (~30M pure-conv, 512 px aligned face crops) for the "
            "Faces step, a second face model next to LocalSR Faces. Planned model; weights are "
            "not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="Pure-conv (~30M)",
        native_scale=1,
        purposes=(ModelPurpose.FACE_RECOVERY,),
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=0,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_astro_denoise_x1",
        detail=ModelDetail.FAITHFUL,
        name="LocalSR Astro Denoise",
        filename="",
        role="Linear-light denoising for astrophotography and 32-bit FITS",
        stage="astro",
        description=(
            "Linear-light 1× astrophotography denoiser (AstroDenoise-NAFNet, 18.01M parameters) "
            "for 32-bit FITS deep-sky masters and nightscapes. Planned model; weights are not "
            "published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="AstroDenoise-NAFNet",
        native_scale=1,
        purposes=(ModelPurpose.ASTRO, ModelPurpose.DENOISE),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=96,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_astro_deconv_x1",
        detail=ModelDetail.FAITHFUL,
        name="LocalSR Astro Deconvolution",
        filename="",
        role="Star PSF deconvolution for astrophotography and 32-bit FITS",
        stage="astro",
        description=(
            "Linear-light 1× optical star PSF deconvolution model (AstroDeconv-NAFNet, 21.73M "
            "parameters) for 32-bit FITS deep-sky masters. Planned model; weights are not "
            "published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="AstroDeconv-NAFNet",
        native_scale=1,
        purposes=(ModelPurpose.ASTRO, ModelPurpose.DEBLUR),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=96,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_raw_bayer_x1",
        detail=ModelDetail.FAITHFUL,
        name="LocalSR RAW Bayer",
        filename="",
        role="Joint demosaic and denoise for Bayer camera RAWs",
        stage="raw",
        description=(
            "Sensor-space 1× joint demosaic and denoise model (2×2 packed NAFNet, 28.02M "
            "parameters) writing Linear DNG output. Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="RAW-NAFNet (2×2 Bayer)",
        native_scale=1,
        purposes=(ModelPurpose.RAW,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_raw_xtrans_x1",
        detail=ModelDetail.FAITHFUL,
        name="LocalSR RAW X-Trans",
        filename="",
        role="Joint demosaic and denoise for Fujifilm X-Trans RAWs",
        stage="raw",
        description=(
            "Sensor-space 1× joint demosaic and denoise model (6×6 packed NAFNet, 21.75M "
            "parameters) for Fujifilm X-Trans sensors, writing Linear DNG output. Planned model; "
            "weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="RAW-NAFNet (6×6 X-Trans)",
        native_scale=1,
        purposes=(ModelPurpose.RAW,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=48,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_raw_linear_x1",
        detail=ModelDetail.FAITHFUL,
        name="LocalSR RAW Linear",
        filename="",
        role="Linear-light denoise for demosaiced and linear DNG RAWs",
        stage="raw",
        description=(
            "Linear-light 1× RAW denoiser (NAFNet) for linear DNG and other non-Bayer/non-X-Trans "
            "camera RAWs, writing Linear DNG output. Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="RAW-NAFNet (Linear)",
        native_scale=1,
        purposes=(ModelPurpose.RAW,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_manga_x4",
        name="LocalSR Manga",
        filename="",
        role="Black-and-white manga and comics with screentones",
        stage="upscale",
        description=(
            "2× and 4× black-and-white manga and comic upscaler (RealPLKSR, 7.3M parameters) "
            "built to keep screentones, crosshatching, and lettering sharp. Planned model; "
            "weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="RealPLKSR",
        native_scale=4,
        purposes=(ModelPurpose.ILLUSTRATION, ModelPurpose.ANIME),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_cgi_art_x4",
        name="LocalSR CGI & Art",
        filename="",
        role="3D renders, cel art, game textures, and crisp UI",
        stage="upscale",
        description=(
            "4× upscaler (RealPLKSR, 7.3M parameters) for 3D renders, 2D cel art, game textures, "
            "vector diagrams, and desktop UI screenshots. Planned model; weights are not "
            "published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="RealPLKSR",
        native_scale=4,
        purposes=(ModelPurpose.ILLUSTRATION, ModelPurpose.ANIME),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_deblur_x1",
        detail=ModelDetail.FAITHFUL,
        name="LocalSR Deblur",
        filename="",
        role="Fixes lens defocus and camera-shake blur",
        stage="restore",
        description=(
            "1× optical defocus and motion deblur model (Restormer-FiLM, 26.3M parameters) for "
            "missed focus and handheld camera shake. Planned model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="Restormer-FiLM",
        native_scale=1,
        purposes=(ModelPurpose.DEBLUR, ModelPurpose.PHOTO),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=32,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogModel(
        model_id="localsr_reflections_x1",
        detail=ModelDetail.GENERATIVE,
        name="LocalSR Reflections",
        filename="",
        role="Removes glass and window reflections from photos",
        stage="restore",
        description=(
            "1× reflection-removal model for photos taken through glass and windows. Planned "
            "model; weights are not published yet."
        ),
        size_bytes=0,
        sha256="",
        download_url="",
        architecture="Planned",
        native_scale=1,
        purposes=(ModelPurpose.PHOTO,),
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.MEDIUM,
        recommended_halo=0,
        source_url="https://github.com/HerRei/localsr-app-models",
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        commercial_use_status="allowed",
        preset_eligible=False,
        availability=ModelAvailability.COMING_SOON,
    ),
)

CATALOG_BY_ID = {model.model_id: model for model in MODEL_CATALOG}
COMING_SOON_BY_ID = {model.model_id: model for model in COMING_SOON_MODELS}
# The model Dust & scratches uses for wide marks when it is installed (core/repair.py).
INPAINT_MODEL = CATALOG_BY_ID["migan"]
CATALOG_BY_FILENAME = {model.filename: model for model in MODEL_CATALOG}
if SMALL_FACE_MODEL is not None:
    CATALOG_BY_ID[SMALL_FACE_MODEL.model_id] = SMALL_FACE_MODEL
    CATALOG_BY_FILENAME[SMALL_FACE_MODEL.filename] = SMALL_FACE_MODEL


def default_model_directory() -> Path:
    override = os.environ.get("LOCALSR_MODEL_DIR", "").strip()
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "LocalSR" / "models"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "LocalSR" / "models"
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "LocalSR" / "models"


@dataclass(frozen=True)
class ModelFile:
    """One file of a multi-file video model bundle.

    Field names deliberately match what download_model reads, so a bundle
    file rides the existing pinned-download machinery unchanged.
    """

    role: str
    filename: str
    size_bytes: int
    sha256: str
    download_url: str


@dataclass(frozen=True)
class CatalogVideoModel:
    """A temporal video restoration model: several files, one engine.

    Unlike single-image checkpoints these are not Spandrel-loadable; each
    family names vendored engine code (engine_kind) that knows how to load
    and run its bundle. Bundles install into their own directory and are
    downloaded on demand, so the application package never carries them.
    """

    model_id: str
    name: str
    description: str
    family: str
    engine_kind: str
    files: tuple[ModelFile, ...]
    license_name: str
    author: str
    source_url: str
    min_unified_memory_gb: int
    min_vram_gb: int
    temporal_window: int
    temporal_overlap: int
    summary: str = ""
    # The library's dots, on the image models' scales: quality 1 to 4, speed 0 to 3.
    # Speed 0 is slower than any frame-by-frame model. Quality 0 means not rated.
    quality_tier: int = 0
    speed_tier: int = 0
    # The size in plain words when the family has several members ("Full detail", "Compact").
    variant: str = ""
    # Planned/implemented architecture and native scale factors (especially for coming-soon models).
    architecture: str = ""
    scales: tuple[int, ...] = ()
    availability: ModelAvailability = ModelAvailability.AVAILABLE
    # Unpublished training losses default to texture.
    detail: ModelDetail = ModelDetail.TEXTURE
    # Backends this checkpoint cannot run on (e.g. ("mps",) for FP8 weights on Apple GPUs).
    unsupported_backends: tuple[str, ...] = ()
    # Optional stricter AMD ROCm floor when real-hardware low-VRAM measurements exist only for CUDA.
    min_rocm_vram_gb: int = 0

    @property
    def total_size_bytes(self) -> int:
        return sum(file.size_bytes for file in self.files)

    @property
    def license_url(self) -> str:
        return license_url_for(self.license_name)

    @property
    def terms_acceptance_required(self) -> bool:
        return "NC" in self.license_name.upper()


# Immutable revision-pinned URLs: numz/SeedVR2_comfyUI at commit
# 09ced71023636e9bc8cdf9cdecfb2625d1e691e8. Sizes and SHA-256 digests match
# the upstream model registry and the HuggingFace LFS metadata.
_SEEDVR2_BASE = (
    "https://huggingface.co/numz/SeedVR2_comfyUI/resolve/09ced71023636e9bc8cdf9cdecfb2625d1e691e8"
)
# The Q4_K_M GGUFs (3B, 7B, 7B Sharp) are the AInVFX mirror of cmeka/SeedVR2-GGUF at commit
# d815ba1097e3bb6afb121f961545782ae0bbdaa8; size and SHA-256 are its LFS metadata.
_SEEDVR2_GGUF_BASE = (
    "https://huggingface.co/AInVFX/SeedVR2_comfyUI/resolve/d815ba1097e3bb6afb121f961545782ae0bbdaa8"
)
_SEEDVR2_VAE = ModelFile(
    role="vae",
    filename="ema_vae_fp16.safetensors",
    size_bytes=501_324_814,
    sha256="20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1",
    download_url=f"{_SEEDVR2_BASE}/ema_vae_fp16.safetensors?download=true",
)

# The 3B Q4 DiT: SeedVR2-3B Q4 for video, and Recover (Labs) for single photos, from one folder.
_SEEDVR2_3B_Q4_DIT = ModelFile(
    role="dit",
    filename="seedvr2_ema_3b-Q4_K_M.gguf",
    size_bytes=1_995_344_224,
    sha256="e665e3909de1a8c88a69c609bca9d43ff5a134647face2ce4497640cc3597f0e",
    download_url=f"{_SEEDVR2_GGUF_BASE}/seedvr2_ema_3b-Q4_K_M.gguf?download=true",
)

# Immutable revision-pinned URLs: JunhaoZhuang/FlashVSR-v1.1 at commit
# 2aa7e1f3ab50e743537d1eca243fb0bff442b336 (model card: Apache-2.0). Sizes and SHA-256
# digests are the HuggingFace LFS metadata of that revision. The Tiny pipeline does not
# use the repository's Wan2.1 VAE, so the bundle leaves it out. The two .ckpt files are
# pickles; the engine loads them with torch.load(weights_only=True) after the bundle's
# SHA-256 check.
_FLASHVSR_BASE = (
    "https://huggingface.co/JunhaoZhuang/FlashVSR-v1.1/resolve/"
    "2aa7e1f3ab50e743537d1eca243fb0bff442b336"
)
# Kandinsky VSR 2.0 (Labs). Immutable revision-pinned URLs:
# kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF at commit
# 5932d05392420b67c1dac144d74212c442f0079e (model card: MIT). Sizes and SHA-256 digests are
# the Hugging Face LFS metadata of that revision. The small configuration files are built
# into the engine (localsr/video_models/kandinsky_vsr), so only the weights are downloaded;
# the engine reads only the latent upscaler the job's scale uses from the bank.
_KVSR_BASE = (
    "https://huggingface.co/kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF/resolve/"
    "5932d05392420b67c1dac144d74212c442f0079e"
)
# Lane 131 measured real CUDA streams on Tesla T4 down to 3 GiB (backing 8 GB CUDA);
# AMD ROCm stays at 16 GB until real-weight ROCm cap runs confirm smaller tiers.
KVSR_MIN_VRAM_GB = 8
KVSR_MIN_ROCM_VRAM_GB = 16
KVSR_DESCRIPTION = (
    "Experimental two-step diffusion video upscaling by Kandinsky Lab. Supports 2× and 2.25× "
    "on Apple Metal, NVIDIA CUDA and AMD ROCm, with native 4× on CUDA and ROCm. "
    "Other sizes use a final resize. Needs a Mac with 16 GB of memory, an NVIDIA card with "
    "8 GB or an AMD card with 16 GB. SDR output only."
)

# Immutable revision-pinned URLs: ruchangyao/FlashVSR_plus at commit
# 46b79520946ac67dec94d1566490690953c7debc (model card: Apache-2.0). Sizes and SHA-256
# digests are the HuggingFace LFS metadata of that revision. TCDecoder.ckpt is the same
# file as FlashVSR v1.1's. The bundle leaves out the unused Wan2.1 VAE.
_FLASHVSR_PLUS_BASE = (
    "https://huggingface.co/ruchangyao/FlashVSR_plus/resolve/"
    "46b79520946ac67dec94d1566490690953c7debc"
)


def _flashvsr_plus_files(preset: str, dit_sha256: str, lq_sha256: str) -> tuple[ModelFile, ...]:
    return (
        ModelFile(
            role="dit",
            filename="dit.safetensors",
            size_bytes=5_676_070_392,
            sha256=dit_sha256,
            download_url=f"{_FLASHVSR_PLUS_BASE}/{preset}/dit.safetensors?download=true",
        ),
        ModelFile(
            role="lq_proj",
            filename="lq_proj_in.safetensors",
            size_bytes=1_151_384_272,
            sha256=lq_sha256,
            download_url=f"{_FLASHVSR_PLUS_BASE}/{preset}/lq_proj_in.safetensors?download=true",
        ),
        ModelFile(
            role="tcdecoder",
            filename="TCDecoder.ckpt",
            size_bytes=189_018_333,
            sha256="e224bdcf2f52745cbf4d393ff5374c2ba09e90285d5d19062d2bf63b915b6161",
            download_url=f"{_FLASHVSR_PLUS_BASE}/TCDecoder.ckpt?download=true",
        ),
    )


VIDEO_MODEL_CATALOG: tuple[CatalogVideoModel, ...] = (
    CatalogVideoModel(
        model_id="seedvr2_3b",
        detail=ModelDetail.GENERATIVE,
        variant="Full detail",
        name="SeedVR2-3B — Labs",
        summary="Video restoration over several frames",
        description=(
            "Experimental 3B FP16 video restoration for powerful hardware. Supports "
            "NVIDIA CUDA, AMD ROCm and Apple Metal. Video jobs can take hours or days. "
            "Memory use depends on output size, clip length and offloading; "
            "16 GB does not guarantee a fit. SDR output only."
        ),
        family="seedvr2_3b",
        engine_kind="seedvr2",
        files=(
            ModelFile(
                role="dit",
                filename="seedvr2_ema_3b_fp16.safetensors",
                size_bytes=6_783_018_808,
                sha256=("2fd0e03a3dad24e07086750360727ca437de4ecd456f769856e960ae93e2b304"),
                download_url=(f"{_SEEDVR2_BASE}/seedvr2_ema_3b_fp16.safetensors?download=true"),
            ),
            _SEEDVR2_VAE,
        ),
        license_name="Apache-2.0",
        author="ByteDance Seed · numz",
        source_url="https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler",
        min_unified_memory_gb=16,
        min_vram_gb=16,
        temporal_window=9,
        temporal_overlap=2,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
    ),
    CatalogVideoModel(
        model_id="seedvr2_3b_fp8",
        detail=ModelDetail.GENERATIVE,
        variant="Compact",
        name="SeedVR2-3B FP8 — Labs",
        summary="Video restoration over several frames",
        description=(
            "Experimental 3B FP8 video restoration for powerful NVIDIA CUDA or AMD ROCm GPUs. "
            "Smaller download and weight storage than FP16, but video jobs can still take "
            "hours or days. Working memory depends on output size, clip length and "
            "offloading; a smaller download does not guarantee a fit. SDR output only."
        ),
        family="seedvr2_3b",
        engine_kind="seedvr2",
        files=(
            ModelFile(
                role="dit",
                filename="seedvr2_ema_3b_fp8_e4m3fn.safetensors",
                size_bytes=3_391_544_696,
                sha256=("3bf1e43ebedd570e7e7a0b1b60d6a02e105978f505c8128a241cde99a8240cff"),
                download_url=(
                    f"{_SEEDVR2_BASE}/seedvr2_ema_3b_fp8_e4m3fn.safetensors?download=true"
                ),
            ),
            _SEEDVR2_VAE,
        ),
        license_name="Apache-2.0",
        author="ByteDance Seed · numz",
        source_url="https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler",
        min_unified_memory_gb=0,
        min_vram_gb=12,
        temporal_window=9,
        temporal_overlap=2,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        unsupported_backends=("mps",),
    ),
    CatalogVideoModel(
        model_id="seedvr2_3b_q4",
        detail=ModelDetail.GENERATIVE,
        variant="Light",
        name="SeedVR2-3B Q4 — Labs",
        summary="Video restoration over several frames",
        description=(
            "Experimental 3B Q4 video restoration for powerful hardware. Supports "
            "NVIDIA CUDA, AMD ROCm and Apple Metal. It is the smallest download "
            "and needs the least memory of the three 3B sizes, and gave the same result as Full "
            "detail in our tests. Video jobs can still take hours or days, and working "
            "memory depends on output size, clip length and offloading. SDR output only."
        ),
        family="seedvr2_3b",
        engine_kind="seedvr2",
        files=(_SEEDVR2_3B_Q4_DIT, _SEEDVR2_VAE),
        license_name="Apache-2.0",
        author="ByteDance Seed · cmeka · AInVFX",
        source_url="https://huggingface.co/AInVFX/SeedVR2_comfyUI",
        min_unified_memory_gb=16,
        min_vram_gb=8,
        temporal_window=9,
        temporal_overlap=2,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
    ),
    # The two 7B models are one family of their own (its folder holds the 7B files; the VAE
    # is the 3B family's VAE again, a second 0.5 GB copy for people who use both).
    # Measured on 30 November 2026, one 29-frame clip at a 1080p target. RX 9060 XT 16 GB with
    # the app's low-memory plan: 5.76 GiB of graphics memory (7B Sharp 5.75; 3B Q4 5.56) and
    # 11.3 GiB of system memory (3B Q4 7.1), so min_vram_gb 8 holds on that card. M1 Pro 16 GB:
    # both 7B models ran out of memory at 1080p ("ran out of memory during enhancing" after
    # about 85 s) and finished at 1280x720 (7.4 GiB peak, heavy swapping) and at 1600x900 (9.3
    # GiB, heavy swapping). No 24 GB Mac was measured: min_unified_memory_gb 24 is the next size
    # above the one that failed, not a measurement.
    CatalogVideoModel(
        model_id="seedvr2_7b_q4",
        detail=ModelDetail.GENERATIVE,
        variant="Balanced",
        name="SeedVR2-7B Q4 — Labs",
        summary="Video restoration over several frames",
        description=(
            "Experimental 7B Q4 video restoration for powerful hardware. Supports "
            "NVIDIA CUDA, AMD ROCm and Apple Metal. It is the larger SeedVR2 model, "
            "with a larger download and higher system memory use than 3B Q4. Video jobs can "
            "take hours or days, and working memory depends on output size, clip length "
            "and offloading. SDR output only."
        ),
        family="seedvr2_7b",
        engine_kind="seedvr2",
        files=(
            ModelFile(
                role="dit",
                filename="seedvr2_ema_7b-Q4_K_M.gguf",
                size_bytes=4_758_306_592,
                sha256=("db9cb2ad90ebd40d2e8c29da2b3fc6fd03ba87cd58cbadceccca13ad27162789"),
                download_url=(f"{_SEEDVR2_GGUF_BASE}/seedvr2_ema_7b-Q4_K_M.gguf?download=true"),
            ),
            _SEEDVR2_VAE,
        ),
        license_name="Apache-2.0",
        author="ByteDance Seed · cmeka · AInVFX",
        source_url="https://huggingface.co/AInVFX/SeedVR2_comfyUI",
        min_unified_memory_gb=24,
        min_vram_gb=8,
        temporal_window=9,
        temporal_overlap=2,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
    ),
    CatalogVideoModel(
        model_id="seedvr2_7b_sharp_q4",
        detail=ModelDetail.GENERATIVE,
        variant="High detail",
        name="SeedVR2-7B Sharp Q4 — Labs",
        summary="Video restoration over several frames",
        description=(
            "Experimental 7B Sharp Q4 video restoration for powerful hardware. Supports "
            "NVIDIA CUDA, AMD ROCm and Apple Metal. It is ByteDance's crisper variant of "
            "the 7B model, with the same download size and memory need as 7B Q4. Video jobs "
            "can take hours or days, and working memory depends on output size, clip "
            "length and offloading. SDR output only."
        ),
        family="seedvr2_7b",
        engine_kind="seedvr2",
        files=(
            ModelFile(
                role="dit",
                filename="seedvr2_ema_7b_sharp-Q4_K_M.gguf",
                size_bytes=4_758_306_592,
                sha256=("7aed800ac4eb8e0d18569a954c0ff35f5a1caa3ed5d920e66cc31405f75b6e69"),
                download_url=(
                    f"{_SEEDVR2_GGUF_BASE}/seedvr2_ema_7b_sharp-Q4_K_M.gguf?download=true"
                ),
            ),
            _SEEDVR2_VAE,
        ),
        license_name="Apache-2.0",
        author="ByteDance Seed · cmeka · AInVFX",
        source_url="https://huggingface.co/AInVFX/SeedVR2_comfyUI",
        min_unified_memory_gb=24,
        min_vram_gb=8,
        temporal_window=9,
        temporal_overlap=2,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
    ),
    CatalogVideoModel(
        model_id="flashvsr_v11",
        detail=ModelDetail.GENERATIVE,
        name="FlashVSR v1.1 — Labs",
        description=(
            "Experimental one-step diffusion video upscaling (Tiny pipeline) for Apple silicon "
            "(MLX), supported AMD graphics cards with ROCm and NVIDIA CUDA. Tiles large frames, "
            "so jobs can take hours. Needs 8 GB unified or 12 GB GPU memory. "
            "FlashVSR on 8 GB Apple silicon Macs needs 5 GB of free memory. It upscales 480p "
            "and 720p up to 2160p, but much more slowly than with 16 GB: two to three minutes "
            "per 2160p frame on an M1 Pro limited to 8 GB. SDR output only."
        ),
        summary="Video upscaling in one diffusion step",
        family="flashvsr_v11",
        engine_kind="flashvsr",
        files=(
            ModelFile(
                role="dit",
                filename="diffusion_pytorch_model_streaming_dmd.safetensors",
                size_bytes=5_676_070_392,
                sha256="bd28180edcf3446c028e32fc6b731a80bf7e4da2ab4caac3186b9499964d37be",
                download_url=(
                    f"{_FLASHVSR_BASE}/diffusion_pytorch_model_streaming_dmd.safetensors"
                    "?download=true"
                ),
            ),
            ModelFile(
                role="lq_proj",
                filename="LQ_proj_in.ckpt",
                size_bytes=575_694_948,
                sha256="d6d011cdaaba6a52645086caa08fa04124e746f6ca568140a24007591142bfd2",
                download_url=f"{_FLASHVSR_BASE}/LQ_proj_in.ckpt?download=true",
            ),
            ModelFile(
                role="tcdecoder",
                filename="TCDecoder.ckpt",
                size_bytes=189_018_333,
                sha256="e224bdcf2f52745cbf4d393ff5374c2ba09e90285d5d19062d2bf63b915b6161",
                download_url=f"{_FLASHVSR_BASE}/TCDecoder.ckpt?download=true",
            ),
        ),
        license_name="Apache-2.0",
        author="Junhao Zhuang et al. · OpenImagingLab",
        source_url="https://github.com/OpenImagingLab/FlashVSR",
        min_unified_memory_gb=8,
        min_vram_gb=12,
        # 37 frames + 4 repeated = 41 = 8*5 + 1: the stream yields exactly 37 frames.
        temporal_window=37,
        temporal_overlap=8,
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.SLOW,
    ),
    CatalogVideoModel(
        model_id="kandinsky_vsr_2_q8",
        name="Kandinsky VSR 2.0 — Labs",
        description=KVSR_DESCRIPTION,
        summary="Video upscaling in two diffusion steps",
        family="kandinsky_vsr_2",
        engine_kind="kandinsky_vsr",
        files=(
            ModelFile(
                role="transformer",
                filename="Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf",
                size_bytes=1_517_321_824,
                sha256="c89c35dfcf858cd72c494adad7561a456b1641681b628f7c85ebf1e9f180ea75",
                download_url=(
                    f"{_KVSR_BASE}/Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf?download=true"
                ),
            ),
            ModelFile(
                role="vae",
                filename="kandinsky_vsr_2_kvae_bf16.safetensors",
                size_bytes=3_477_800_286,
                sha256="76460024619d6be1618bea3d676b0164f597106f0a518cae306f71b66433266e",
                download_url=f"{_KVSR_BASE}/vae/diffusion_pytorch_model.safetensors?download=true",
            ),
            ModelFile(
                role="latent_upscaler",
                filename="kandinsky_vsr_2_latent_upscalers.safetensors",
                size_bytes=7_308_101_968,
                sha256="ee43faf02cda418cf368a9c391e27f90045b440d16088ad0c3d1a04b763dcd91",
                download_url=(
                    f"{_KVSR_BASE}/latent_upscaler/diffusion_pytorch_model.safetensors"
                    "?download=true"
                ),
            ),
        ),
        license_name="MIT",
        author="Kandinsky Lab",
        source_url="https://github.com/kandinskylab/kandinsky-6-sr",
        min_unified_memory_gb=16,
        min_vram_gb=KVSR_MIN_VRAM_GB,
        min_rocm_vram_gb=KVSR_MIN_ROCM_VRAM_GB,
        # One window of the largest plan (plans.py): 33 frames, 8 shared with the next.
        temporal_window=33,
        temporal_overlap=8,
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=0,
        scales=(2, 4),
    ),
    CatalogVideoModel(
        model_id="flashvsr_plus_turbo",
        detail=ModelDetail.GENERATIVE,
        name="FlashVSR+ Turbo — Labs",
        description=(
            "Experimental one-step diffusion video upscaling that invents fine detail. Turbo "
            "uses local attention in most layers, so large frames run faster than with Base. "
            "NVIDIA CUDA and AMD ROCm only. Tiles large frames, so jobs can take hours. Needs "
            "12 GB GPU memory. SDR output only."
        ),
        summary="Faster video upscaling in one diffusion step",
        family="flashvsr_plus_turbo",
        engine_kind="flashvsr",
        files=_flashvsr_plus_files(
            "turbo",
            dit_sha256="7862b92178176fa3aebc34c6c071daca6b56ab1dddb8e7ff9a01c47f5226ec8b",
            lq_sha256="e77b378ae12342eefbb58f924256f362a151b93ce73dd32808fcdaca9c051496",
        ),
        license_name="Apache-2.0",
        author="Ruchang Yao et al. · OpenImagingLab",
        source_url="https://github.com/OpenImagingLab/FlashVSR_Plus",
        min_unified_memory_gb=0,
        min_vram_gb=12,
        # 45 frames + 4 repeated = 49 = 16*3 + 1: the stream yields exactly 45 frames.
        temporal_window=45,
        temporal_overlap=8,
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.SLOW,
        unsupported_backends=("mps",),
    ),
    CatalogVideoModel(
        model_id="flashvsr_plus_base",
        detail=ModelDetail.GENERATIVE,
        name="FlashVSR+ Base — Labs",
        description=(
            "Experimental one-step diffusion video upscaling that invents fine detail, with "
            "global attention in every layer. NVIDIA CUDA and AMD ROCm only. Tiles large "
            "frames, so jobs can take hours. Needs 12 GB GPU memory. SDR output only."
        ),
        summary="Video upscaling in one diffusion step",
        family="flashvsr_plus_base",
        engine_kind="flashvsr",
        files=_flashvsr_plus_files(
            "base",
            dit_sha256="58d64c1f1b3a559bafb69bb014f3ab2745e800c89435afdc154966eb96bc7459",
            lq_sha256="a1fe997f19060171db8dd4d58c30debc78ddfcc357b63481798792a38a356d8d",
        ),
        license_name="Apache-2.0",
        author="Ruchang Yao et al. · OpenImagingLab",
        source_url="https://github.com/OpenImagingLab/FlashVSR_Plus",
        min_unified_memory_gb=0,
        min_vram_gb=12,
        temporal_window=45,
        temporal_overlap=8,
        quality_tier=QualityTier.MAXIMUM,
        speed_tier=SpeedTier.SLOW,
        unsupported_backends=("mps",),
    ),
    # Live ×2 (Labs): LocalSR's own PULSE 32x4 ×2 student (78,060 parameters) of Photo M,
    # which runs whole 720p frames on the Neural Engine in a streaming decode -> predict ->
    # encode loop (core/live_video.py). Apple silicon only; offered only while the user's
    # Settings › Labs switch is on. Published in HerRei/localsr-app-models under
    # PolyForm-Shield-1.0.0; its training frames come from REDS (CC BY 4.0), NTIA and NASA
    # (public domain), credited in docs/model-licenses.md and THIRD_PARTY_NOTICES.md.
    CatalogVideoModel(
        model_id=LIVE_MODEL_ID,
        detail=ModelDetail.FAITHFUL,
        name="LocalSR Live ×2 — Labs",
        summary="Fast 2× video upscaling for clips up to 720p",
        description=(
            "Upscales videos up to 1280×720 to twice their size on the Neural Engine of Apple "
            "silicon Macs: about 20 frames a second on an M1 Pro, hardware encoding "
            "included. A small model (PULSE, 78,000 parameters) trained from LocalSR Photo M; "
            "it sharpens edges and removes compression blocks without drawing new detail. "
            f"{LIVE_TRAINING_CREDIT}."
        ),
        family="localsr_live",
        engine_kind=LIVE_ENGINE_KIND,
        architecture="PULSE",
        scales=(2,),
        files=(
            ModelFile(
                role="weights",
                filename="2xLocalSRLive_PULSE-32x4.safetensors",
                size_bytes=313_192,
                sha256="bfc55174cc2719d86e15407c6f2e0eef1d4fe3fc6fc172e96972c86083ad9227",
                download_url=(
                    "https://github.com/HerRei/localsr-app-models/releases/download/"
                    f"{LIVE_MODEL_REVISION}/2xLocalSRLive_PULSE-32x4.safetensors"
                ),
            ),
        ),
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        source_url="https://github.com/HerRei/localsr-app-models",
        # One 720p program and a few frames in flight: well under a GB.
        min_unified_memory_gb=8,
        min_vram_gb=0,
        temporal_window=1,
        temporal_overlap=0,
        quality_tier=QualityTier.HIGH,
        speed_tier=SpeedTier.FAST,
        # The Neural Engine only: no NVIDIA, AMD, Intel or CPU route.
        unsupported_backends=("cuda", "rocm", "directml", "xpu", "openvino", "qnn", "cpu"),
    ),
)
VIDEO_CATALOG_BY_ID = {model.model_id: model for model in VIDEO_MODEL_CATALOG}

COMING_SOON_VIDEO_MODELS: tuple[CatalogVideoModel, ...] = (
    CatalogVideoModel(
        model_id="localsr_video_denoise",
        name="LocalSR Video Denoise",
        summary="Multi-frame temporal video denoising",
        description=(
            "1× temporal video denoiser (Gated Shift-NAFNet, 7-frame window, 6.45M parameters) "
            "for high-ISO camera noise, codec compression, and 10-bit Log/HDR footage. Planned "
            "model; weights are not published yet."
        ),
        family="localsr_video_denoise",
        engine_kind="shift_nafnet_denoise",
        architecture="Gated Shift-NAFNet",
        scales=(1,),
        files=(),
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        source_url="https://github.com/HerRei/localsr-app-models",
        min_unified_memory_gb=0,
        min_vram_gb=0,
        temporal_window=7,
        temporal_overlap=0,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogVideoModel(
        model_id="localsr_vsr_x2",
        variant="2×",
        name="LocalSR Video SR ×2",
        summary="2× multi-frame temporal video upscaling",
        description=(
            "2× multi-frame temporal video upscaler (Gated Shift-PLK-U, 7-frame window, ~10.3M "
            "parameters) with 4-slider restoration control. Planned model; weights are not "
            "published yet."
        ),
        family="localsr_vsr",
        engine_kind="shift_plk_vsr",
        architecture="Gated Shift-PLK-U",
        scales=(2,),
        files=(),
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        source_url="https://github.com/HerRei/localsr-app-models",
        min_unified_memory_gb=0,
        min_vram_gb=0,
        temporal_window=7,
        temporal_overlap=0,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogVideoModel(
        model_id="localsr_vsr_x4",
        variant="4×",
        name="LocalSR Video SR ×4",
        summary="4× multi-frame temporal video upscaling",
        description=(
            "4× multi-frame temporal video upscaler (Gated Shift-PLK-U, 7-frame window, ~10.3M "
            "parameters) with 4-slider restoration control. Planned model; weights are not "
            "published yet."
        ),
        family="localsr_vsr",
        engine_kind="shift_plk_vsr",
        architecture="Gated Shift-PLK-U",
        scales=(4,),
        files=(),
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        source_url="https://github.com/HerRei/localsr-app-models",
        min_unified_memory_gb=0,
        min_vram_gb=0,
        temporal_window=7,
        temporal_overlap=0,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogVideoModel(
        model_id="localsr_deint_clean",
        variant="Clean",
        name="LocalSR Deint Clean",
        summary="Neural bob-deinterlacing",
        description=(
            "1× parity-aware neural bob-deinterlacer (Shift-NAFNet, 5-field window, 3.62M "
            "parameters) for interlaced video. Planned model; weights are not published yet."
        ),
        family="localsr_deint",
        engine_kind="shift_nafnet_deint",
        architecture="Shift-NAFNet (5-field parity-aware)",
        scales=(1,),
        files=(),
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        source_url="https://github.com/HerRei/localsr-app-models",
        min_unified_memory_gb=0,
        min_vram_gb=0,
        temporal_window=5,
        temporal_overlap=0,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogVideoModel(
        model_id="localsr_analog_vhs_dvd",
        variant="VHS / DVD",
        name="LocalSR Analog VHS/DVD",
        summary="Deinterlace and analog VHS, MiniDV, and DVD cleanup",
        description=(
            "1× neural deinterlacer and analog restoration model (Shift-NAFNet, 7-field window, "
            "5.56M parameters) for VHS, S-VHS, MiniDV, and DVD transfers. Planned model; weights "
            "are not published yet."
        ),
        family="localsr_deint",
        engine_kind="shift_nafnet_deint",
        architecture="Shift-NAFNet (7-field parity-aware)",
        scales=(1,),
        files=(),
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        source_url="https://github.com/HerRei/localsr-app-models",
        min_unified_memory_gb=0,
        min_vram_gb=0,
        temporal_window=7,
        temporal_overlap=0,
        availability=ModelAvailability.COMING_SOON,
    ),
    CatalogVideoModel(
        model_id="localsr_video_flicker",
        name="LocalSR Video Flicker Fix",
        summary="Reduces temporal flicker after frame-by-frame upscaling",
        description=(
            "1× post-upscale temporal flicker-fix pass (planned TemporalFix / BC2 consistency "
            "model, 4-frame window). Planned model; weights are not published yet."
        ),
        family="localsr_video_flicker",
        engine_kind="video_flicker",
        architecture="TemporalFix / BC2",
        scales=(1,),
        files=(),
        license_name="PolyForm-Shield-1.0.0",
        author="Hermes Reisner",
        source_url="https://github.com/HerRei/localsr-app-models",
        min_unified_memory_gb=0,
        min_vram_gb=0,
        temporal_window=4,
        temporal_overlap=0,
        availability=ModelAvailability.COMING_SOON,
    ),
)
COMING_SOON_VIDEO_BY_ID = {model.model_id: model for model in COMING_SOON_VIDEO_MODELS}


def all_catalog_models() -> tuple[CatalogModel, ...]:
    """All image/step models shown in the library (available and coming soon)."""
    return MODEL_CATALOG + COMING_SOON_MODELS


def all_video_models() -> tuple[CatalogVideoModel, ...]:
    """All video models shown in the library (available and coming soon)."""
    return VIDEO_MODEL_CATALOG + COMING_SOON_VIDEO_MODELS


def coming_soon_model(model_id: str) -> CatalogModel | CatalogVideoModel | None:
    """Return the coming-soon image or video entry for ``model_id``, or None."""
    if not model_id:
        return None
    return COMING_SOON_BY_ID.get(model_id) or COMING_SOON_VIDEO_BY_ID.get(model_id)


def coming_soon_error_message(model: CatalogModel | CatalogVideoModel) -> str:
    """Plain refusal message when a normal job or download targets a coming-soon model."""
    return f"{model.name} is coming soon and can't be used yet."


STANDIN_ENV_PREFIX = "LOCALSR_DEV_STANDIN_"


def standin_env_var(model_id: str) -> str:
    """Environment variable naming a local `.safetensors` stand-in for ``model_id``."""
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", model_id).strip("_").upper()
    return f"{STANDIN_ENV_PREFIX}{normalized}"


def resolve_standin_checkpoint(model_id: str) -> Path | None:
    """Return a developer-only local `.safetensors` path for a coming-soon model, or None.

    OFF by default: returns None unless ``LOCALSR_DEV_STANDIN_<MODEL_ID>`` is set. Never
    overrides pinned available models, refuses non-`.safetensors` checkpoints, and logs loudly
    whenever a stand-in checkpoint is active.
    """
    model = coming_soon_model(model_id)
    if model is None:
        return None
    env_name = standin_env_var(model_id)
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if candidate.suffix.lower() != ".safetensors":
        raise ValueError(
            f"Developer stand-in for {model.name} requires a .safetensors file, "
            f"not {candidate.name or raw}."
        )
    if not candidate.is_file():
        raise FileNotFoundError(
            f"Developer stand-in checkpoint not found for {model.name} ({env_name}): {candidate}"
        )
    resolved = candidate.resolve()
    logger.warning(
        "DEVELOPER STAND-IN ACTIVE (%s): using unpinned local checkpoint %s for coming-soon "
        "model %s (%s).",
        env_name,
        resolved,
        model.name,
        model.model_id,
    )
    return resolved


# Frame interpolation models: optional stages of a video job, never video engines.
# RIFE 4.26 was selected using synthetic held-out-frame comparisons; the
# Practical-RIFE README places its model links under the project's MIT license. The official copy sits in a
# Google Drive archive that cannot serve pinned downloads; HolyWu/vs-rife (MIT) publishes
# the same bytes as a release asset, and the size and SHA-256 below are those of
# train_log/flownet.pkl in the official archive.
INTERPOLATION_MODEL_CATALOG: tuple[CatalogVideoModel, ...] = (
    CatalogVideoModel(
        model_id="rife_4_26",
        detail=ModelDetail.GENERATIVE,
        name="RIFE 4.26 — Labs",
        description=(
            "Makes in-between frames for smoother motion: 2× or 4× the frame rate, or 60 or "
            "120 fps. Small and fast; runs on Apple, NVIDIA and AMD GPUs and on the CPU. "
            "Very fast motion can smear, and scene cuts are kept as cuts."
        ),
        summary="In-between frames for smoother motion",
        family="rife_4_26",
        engine_kind="rife",
        files=(
            ModelFile(
                role="flownet",
                filename="flownet_v4.26.pkl",
                size_bytes=24_636_301,
                sha256="45c7f74156704769dc9f85cfcaf8552e1e926f9399dcfa3a553dee88fac6f53f",
                download_url=(
                    "https://github.com/HolyWu/vs-rife/releases/download/model/flownet_v4.26.pkl"
                ),
            ),
        ),
        license_name="MIT",
        author="hzwer · Practical-RIFE",
        source_url="https://github.com/hzwer/Practical-RIFE",
        min_unified_memory_gb=8,
        min_vram_gb=2,
        temporal_window=2,
        temporal_overlap=1,
    ),
)
INTERPOLATION_CATALOG_BY_ID = {model.model_id: model for model in INTERPOLATION_MODEL_CATALOG}
DEFAULT_INTERPOLATION_MODEL_ID = "rife_4_26"

# Audio cleanup models: optional speech-denoising stage for video jobs.
# Rikorose/DeepFilterNet dual-licenses all code and model weights under MIT OR Apache-2.0.
# Ceva/DPDFNet licenses its code and model weights under Apache-2.0.
AUDIO_MODEL_CATALOG: tuple[CatalogVideoModel, ...] = (
    CatalogVideoModel(
        model_id="deepfilternet3",
        detail=ModelDetail.FAITHFUL,
        name="DeepFilterNet3",
        description=(
            "Removes background noise such as hum, wind and hiss from speech at 48 kHz. "
            "Runs on CPU via ONNX Runtime; music may sound worse."
        ),
        summary="Speech noise removal",
        family="deepfilternet3",
        engine_kind="deepfilternet3",
        files=(
            ModelFile(
                role="onnx_archive",
                filename="DeepFilterNet3_onnx.tar.gz",
                size_bytes=7_983_136,
                sha256="c94d91f70911001c946e0fabb4aa9adc37045f45a03b56008cb0c8244cb63616",
                download_url=(
                    "https://github.com/Rikorose/DeepFilterNet/raw/"
                    "7b14b895fe7fc42cab72b4a4c1e49c982bd6404b/models/DeepFilterNet3_onnx.tar.gz"
                ),
            ),
        ),
        license_name="MIT OR Apache-2.0",
        author="Hendrik Schröter · DeepFilterNet",
        source_url="https://github.com/Rikorose/DeepFilterNet",
        min_unified_memory_gb=1,
        min_vram_gb=0,
        temporal_window=0,
        temporal_overlap=0,
    ),
    CatalogVideoModel(
        model_id="dpdfnet8_48khz_hr",
        detail=ModelDetail.FAITHFUL,
        name="DPDFNet",
        description=(
            "Stronger speech noise removal at 48 kHz using dual-path recurrent modeling. "
            "Runs on CPU via ONNX Runtime; music may sound worse."
        ),
        summary="Stronger speech noise removal",
        family="dpdfnet8_48khz_hr",
        engine_kind="dpdfnet",
        files=(
            ModelFile(
                role="onnx_model",
                filename="dpdfnet8_48khz_hr.onnx",
                size_bytes=14_857_107,
                sha256="7b3afbb260a08fe9af3d16e3bda992971be1e7e951d1dee7c2d235f5c43f5631",
                download_url=(
                    "https://huggingface.co/Ceva-IP/DPDFNet/resolve/"
                    "dd6818d00f50c836fed43a6243ebe49116de5964/onnx/dpdfnet8_48khz_hr.onnx"
                ),
            ),
        ),
        license_name="Apache-2.0",
        author="Ceva · DPDFNet",
        source_url="https://github.com/ceva-ip/DPDFNet",
        min_unified_memory_gb=1,
        min_vram_gb=0,
        temporal_window=0,
        temporal_overlap=0,
    ),
)
AUDIO_CATALOG_BY_ID = {model.model_id: model for model in AUDIO_MODEL_CATALOG}
DEFAULT_AUDIO_MODEL_ID = "deepfilternet3"


@dataclass(frozen=True)
class ComponentLicense:
    """The licence of one part of a bundle, for the library's attribution line."""

    part: str
    license_name: str
    holder: str
    url: str


@dataclass(frozen=True)
class CatalogPhotoModel(CatalogVideoModel):
    """A photo model that comes as several files and runs on its own engine code.

    It installs like a video bundle (its own directory, pinned files, SHA-256 checks) but is
    a photo job's main model: ``scales`` are the factors it runs at natively, ``parameters``
    the step parameters its stage may carry. ``min_unified_memory_gb`` and ``min_vram_gb``
    say where it can run; ``peak_memory_bytes`` and ``peak_vram_bytes`` describe the
    resident pipeline. The Kandinsky engine chooses a plan from the memory available.
    """

    parameters: tuple[str, ...] = ()
    quantized: bool = False
    # Too slow on the CPU to offer there (measured); the engine refuses it and the window hides it.
    gpu_only: bool = False
    peak_memory_bytes: int = 0
    peak_vram_bytes: int = 0
    licenses: tuple[ComponentLicense, ...] = ()


# Kandinsky ImageSR 2.0 (Labs). Immutable revision-pinned URLs: the BF16 bundle at
# kandinskylab/Kandinsky-ImageSR-2.0@7b97cf49816622f60b1b5282dab0e1d24b553171 and the Q8_0
# transformer at kandinskylab/Kandinsky-ImageSR-2.0-GGUF@c81ed13a3095b61319473e1c32ae620e0a68db9d.
# Sizes and SHA-256 digests are the HuggingFace LFS metadata of those revisions, checked against
# the downloaded bytes. Both repositories ship the same FLUX.1-schnell VAE; the bundles share
# that one file. The small configuration files are built into the engine
# (localsr/image_models/kandinsky_sr), so only the weights are downloaded.
_KANDINSKY_BASE = (
    "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0/resolve/"
    "7b97cf49816622f60b1b5282dab0e1d24b553171"
)
_KANDINSKY_GGUF_BASE = (
    "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-GGUF/resolve/"
    "c81ed13a3095b61319473e1c32ae620e0a68db9d"
)
_KANDINSKY_VAE = ModelFile(
    role="vae",
    filename="flux1_schnell_vae.safetensors",
    size_bytes=167_666_902,
    sha256="f5b59a26851551b67ae1fe58d32e76486e1e812def4696a4bea97f16604d40a3",
    download_url=f"{_KANDINSKY_BASE}/vae/diffusion_pytorch_model.safetensors?download=true",
)
_KANDINSKY_LICENSES = (
    ComponentLicense(
        part="transformer",
        license_name="MIT",
        holder="Kandinsky Lab",
        url=(
            "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-GGUF/blob/"
            "c81ed13a3095b61319473e1c32ae620e0a68db9d/LICENSE"
        ),
    ),
    ComponentLicense(
        part="vae",
        license_name="Apache-2.0",
        holder="Black Forest Labs (FLUX.1-schnell)",
        url="https://huggingface.co/black-forest-labs/FLUX.1-schnell",
    ),
)
_GIB = 1024**3
# The official INT8 ConvRot transformer (MIT, same holders): pinned at
# kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot@5e70a96166b13154cad9f773d1fc3d66a27f3946, whose
# weights are byte-identical to the 2 Dec revision 6765eaa7 measured in K-bench (SHA256SUMS
# and the LFS metadata of both revisions). LocalSR runs it with its own kernels
# (image_models/kandinsky_sr/int8_convrot.py), not the upstream runtime or comfy-kitchen.
_KANDINSKY_INT8_BASE = (
    "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot/resolve/"
    "5e70a96166b13154cad9f773d1fc3d66a27f3946"
)
_KANDINSKY_INT8_LICENSES = (
    ComponentLicense(
        part="transformer",
        license_name="MIT",
        holder="Kandinsky Lab",
        url=(
            "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot/blob/"
            "5e70a96166b13154cad9f773d1fc3d66a27f3946/LICENSE"
        ),
    ),
    _KANDINSKY_LICENSES[1],
)

# Kandinsky ImageSR 2.0 Flash (Labs): the 2B finetune. Immutable revision-pinned URLs: the Q8_0
# transformer at kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF@4c1adf1eac12d9a48734c28583c834aa9fb77a6d;
# size and SHA-256 are that revision's SHA256SUMS and LFS metadata. Its VAE is the 4B's FLUX.1-schnell
# VAE (the same SHA-256 in kandinskylab/Kandinsky-ImageSR-2.0-Flash@18fa6a871d88c80bc02c92cfe36e8d8eaf98bff6
# SHA256SUMS). The configuration (flash_layout) is built into the engine (kandinsky_sr/flash.py).
_KANDINSKY_FLASH_GGUF_BASE = (
    "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF/resolve/"
    "4c1adf1eac12d9a48734c28583c834aa9fb77a6d"
)
_KANDINSKY_FLASH_LICENSES = (
    ComponentLicense(
        part="transformer",
        license_name="MIT",
        holder="Kandinsky Lab",
        url=(
            "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF/blob/"
            "4c1adf1eac12d9a48734c28583c834aa9fb77a6d/LICENSE"
        ),
    ),
    _KANDINSKY_LICENSES[1],
)
# TAEF1, the optional tiny autoencoder with FLUX.1's latent API (madebyollin/taef1, MIT), pinned
# at b1b2d00e9e440cfbf3dedb34266864da86016ceb; size and SHA-256 are that revision's LFS metadata.
# Infrastructure like the detectors above: no bundle lists it (installed Kandinsky bundles stay
# installed), and the engine fetches it on the first Kandinsky ImageSR job that asks for it,
# through download_model's HTTPS, size, hash and atomic-install policy.
KANDINSKY_TAEF1 = CatalogModel(
    model_id="taef1",
    name="TAEF1 (tiny FLUX.1 autoencoder)",
    filename="taef1.safetensors",
    description="Small autoencoder Kandinsky ImageSR can decode with instead of the FLUX VAE.",
    size_bytes=9_848_636,
    sha256="47a6c2bff850da04b267cab70fe3553fef57255eb9a8e76852baa0a87850e54d",
    download_url=(
        "https://huggingface.co/madebyollin/taef1/resolve/"
        "b1b2d00e9e440cfbf3dedb34266864da86016ceb/diffusion_pytorch_model.safetensors"
    ),
    architecture="Tiny AutoEncoder (TAESD)",
    native_scale=1,
    purposes=(),
    recommended_halo=0,
    source_url="https://huggingface.co/madebyollin/taef1",
    license_name="MIT",
    author="Ollin Boer Bohan",
    memory_factor=0.1,
    time_factor=0.1,
    commercial_use_status="allowed",
    preset_eligible=False,
)
_VOSR_BASE = "https://huggingface.co/CSWRY/VOSR/resolve/f24b3061b7f350b81e1907bdcfc27f71fb4ff3f3"
_VOSR_LICENSES = (
    ComponentLicense(
        "transformer",
        "Apache-2.0",
        "Rongyuan Wu and the VOSR authors",
        "https://github.com/cswry/VOSR/blob/516f292b99cf23c76fdc33351e86dc4f97711fe8/LICENSE",
    ),
    ComponentLicense(
        "vae",
        "Apache-2.0",
        "Qwen-Image Team, Wan Team and The HuggingFace Team",
        "https://huggingface.co/Qwen/Qwen-Image",
    ),
    ComponentLicense(
        "encoder",
        "Apache-2.0",
        "Meta Platforms, Inc. and affiliates",
        "https://github.com/facebookresearch/dinov2/blob/main/LICENSE",
    ),
)
_STEPPE_AYVAE_REV = "7e98b5c01cb1a531032fcfabab90b5a4e44740fd"
_STEPPE_REV = "e6ff1f3b1e3082cc58ebe798a9974a465b137fc0"
_STEPPE_BASE = f"https://huggingface.co/TensorForger/Steppe-AyVAE-2D/resolve/{_STEPPE_REV}"
_STEPPE_AYVAE_2D = ModelFile(
    role="vae",
    filename="ayvae_2d.safetensors",
    size_bytes=363_890_612,
    sha256="a11885cc512098dccb8320ca52ae1e77c26775cf0dfed03bc5d0c9a6de08c927",
    download_url=(
        f"https://huggingface.co/TensorForger/AyVAE-2D/resolve/{_STEPPE_AYVAE_REV}/"
        "ayvae_2d.safetensors?download=true"
    ),
)
_STEPPE_LICENSES = (
    ComponentLicense(
        part="transformer",
        license_name="MIT",
        holder="TensorForger",
        url=f"https://huggingface.co/TensorForger/Steppe-AyVAE-2D/blob/{_STEPPE_REV}/README.md",
    ),
    ComponentLicense(
        part="vae",
        license_name="MIT",
        holder="TensorForger · Kandinsky Lab (KVAE-2D-3.0)",
        url=f"https://huggingface.co/TensorForger/AyVAE-2D/blob/{_STEPPE_AYVAE_REV}/README.md",
    ),
)

PHOTO_MODEL_CATALOG: tuple[CatalogPhotoModel, ...] = (
    CatalogPhotoModel(
        model_id="kandinsky_imagesr_2_q8",
        detail=ModelDetail.GENERATIVE,
        name="Kandinsky ImageSR 2.0 Q8 — Labs",
        description=(
            "Redraws a photo in one step, without a prompt: at the same size with more detail, or "
            "enlarged 2× or 4×. It adds fine detail of its own (single hairs, skin, fabric), which "
            "is made up to fit the photo and not recovered from it. Creativity has three stops, "
            "Faithful, Balanced (the default) and Creative. At 4× the model redraws faces at "
            "every creativity, so they are not the real people, and at Creative they look older. "
            "Clear lettering stays exact; at Creative, damaged lettering can turn into other "
            'letters (in one test "903-A" became "9035A"). It works in tiles of 1024 pixels '
            "of the result and is much slower than the other upscalers. Not on the CPU, DirectML, "
            "Intel or OpenVINO devices, and not for video. "
            "Q8 weights, 4.4 GB: it needs a Mac with 16 GB of memory or a graphics card with "
            "4 GB (6 GB on older NVIDIA cards without native BF16, such as GTX 16xx and "
            "RTX 20xx). Measured on an M1 Pro with 16 GB: about 27 to 28 seconds per tile, "
            "so about 1 minute for a 1 MP photo at the same size, 3 minutes at 2× and 13 "
            "minutes at 4×."
        ),
        summary="One-step diffusion for photos, Q8",
        family="kandinsky_imagesr_2",
        engine_kind="kandinsky_sr",
        files=(
            ModelFile(
                role="transformer",
                filename="Kandinsky-ImageSR-2.0-x1-Q8_0.gguf",
                size_bytes=4_243_504_000,
                sha256="4e56a9da4e37f0114283d2a62bdcf240a7047a3e2252d9fd73568b8f4aff5ac7",
                download_url=(
                    f"{_KANDINSKY_GGUF_BASE}/Kandinsky-ImageSR-2.0-x1-Q8_0.gguf?download=true"
                ),
            ),
            _KANDINSKY_VAE,
        ),
        license_name="MIT AND Apache-2.0",
        author="Kandinsky Lab",
        source_url="https://github.com/kandinskylab/kandinsky-image-sr",
        min_unified_memory_gb=16,
        # 4 GB fits native-BF16 CUDA (sm_80+) and ROCm; non-native-BF16 CUDA runs FP32
        # (smallest plan 4.40 GiB, needing a 6 GB card) and is enforced in kandinsky_sr.
        min_vram_gb=4,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(1, 2, 4),
        parameters=("creativity", "fast_preview_decoder"),
        quantized=True,
        gpu_only=True,
        # Measured on an M1 Pro (16 GB): the process footprint peaked at 11.4 GB at x2.
        # Resident BF16 without MIOpen im2col peaked at 8.07 GiB reserved / 8.43 GiB KFD (lane 491);
        # ROCm MIOpen FAST adds its 4.50 GiB 1024 px VAE decode im2col workspace in lowmem.py (lane 526).
        peak_memory_bytes=int(11.5 * _GIB),
        peak_vram_bytes=int(8.8 * _GIB),
        licenses=_KANDINSKY_LICENSES,
    ),
    CatalogPhotoModel(
        model_id="kandinsky_imagesr_2_bf16",
        detail=ModelDetail.GENERATIVE,
        name="Kandinsky ImageSR 2.0 BF16 — Labs",
        description=(
            "Redraws a photo in one step, without a prompt: at the same size with more detail, or "
            "enlarged 2× or 4×. It adds fine detail of its own (single hairs, skin, fabric), which "
            "is made up to fit the photo and not recovered from it. Creativity has three stops, "
            "Faithful, Balanced (the default) and Creative. At 4× the model redraws faces at "
            "every creativity, so they are not the real people, and at Creative they look older. "
            "Clear lettering stays exact; at Creative, damaged lettering can turn into other "
            'letters (in one test "903-A" became "9035A"). It works in tiles of 1024 pixels '
            "of the result and is much slower than the other upscalers. Not on the CPU, DirectML, "
            "Intel or OpenVINO devices, and not for video. "
            "The release's BF16 weights, 8.1 GB: twice the download of Q8, and it needs a Mac "
            "with 24 GB of memory or a graphics card with 16 GB."
        ),
        summary="One-step diffusion for photos, BF16",
        family="kandinsky_imagesr_2",
        engine_kind="kandinsky_sr",
        files=(
            ModelFile(
                role="transformer",
                filename="kandinsky_imagesr_2_transformer_bf16.safetensors",
                size_bytes=7_929_931_224,
                sha256="ec04f8d456b197bb0281d0ea7bb263f096d4ba3899233fa5c2ff8aceea8796af",
                download_url=(
                    f"{_KANDINSKY_BASE}/transformer/diffusion_pytorch_model.safetensors"
                    "?download=true"
                ),
            ),
            _KANDINSKY_VAE,
        ),
        license_name="MIT AND Apache-2.0",
        author="Kandinsky Lab",
        source_url="https://github.com/kandinskylab/kandinsky-image-sr",
        min_unified_memory_gb=24,
        min_vram_gb=16,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(1, 2, 4),
        parameters=("creativity", "fast_preview_decoder"),
        quantized=False,
        gpu_only=True,
        # Not measured: the Q8 peak plus the 3.4 GiB the BF16 weights take more.
        peak_memory_bytes=int(15.0 * _GIB),
        peak_vram_bytes=int(11.5 * _GIB),
        licenses=_KANDINSKY_LICENSES,
    ),
    CatalogPhotoModel(
        model_id="kandinsky_imagesr_2_int8",
        detail=ModelDetail.GENERATIVE,
        name="Kandinsky ImageSR 2.0 INT8 — Labs",
        description=(
            "Redraws a photo in one step, without a prompt: at the same size with more detail, or "
            "enlarged 2× or 4×. It adds fine detail of its own (single hairs, skin, fabric), which "
            "is made up to fit the photo and not recovered from it. Creativity has three stops, "
            "Faithful, Balanced (the default) and Creative. At 4× the model redraws faces at "
            "every creativity, so they are not the real people, and at Creative they look older. "
            "Clear lettering stays exact; at Creative, damaged lettering can turn into other "
            'letters (in one test "903-A" became "9035A"). It works in tiles of 1024 pixels '
            "of the result and is much slower than the other upscalers. Not for video. "
            "The release's INT8 ConvRot weights, 4.2 GB with the VAE, for supported AMD graphics "
            "cards with ROCm and 16 GB; on other devices use Q8. Measured on a Radeon RX 9060 XT: "
            "2.3 seconds per tile against 2.6 seconds with Q8, and within 0.4 dB of Q8's quality."
        ),
        summary="One-step diffusion for photos, INT8 for AMD",
        family="kandinsky_imagesr_2",
        engine_kind="kandinsky_sr",
        files=(
            ModelFile(
                role="transformer",
                filename="Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors",
                size_bytes=4_002_479_920,
                sha256="0235bdb16fa3c6c1169975b247f70f52127ceecae76b58399955a2172ddaf084",
                download_url=(
                    f"{_KANDINSKY_INT8_BASE}/Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors"
                    "?download=true"
                ),
            ),
            _KANDINSKY_VAE,
        ),
        license_name="MIT AND Apache-2.0",
        author="Kandinsky Lab",
        source_url="https://github.com/kandinskylab/kandinsky-image-sr",
        min_unified_memory_gb=0,
        # Resident only: 3.98 GiB of weights, 10.94 GiB allocated and 12.4 GiB reserved at the
        # peak of a 1024 px tile on the RX 9060 XT (lane 400), so a 16 GB card.
        min_vram_gb=16,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(1, 2, 4),
        parameters=("creativity",),
        quantized=True,
        gpu_only=True,
        # The Apple GPU figure is unused (not offered on Macs); it mirrors the graphics peak.
        peak_memory_bytes=int(11.5 * _GIB),
        peak_vram_bytes=int(11.0 * _GIB),
        licenses=_KANDINSKY_INT8_LICENSES,
        # AMD ROCm only: Apple GPUs and NVIDIA cards have no measured INT8 route (Q8 there).
        unsupported_backends=("mps", "cuda"),
    ),
    CatalogPhotoModel(
        model_id="kandinsky_imagesr_2_flash_q8",
        detail=ModelDetail.GENERATIVE,
        name="Kandinsky ImageSR 2.0 Flash Q8 — Labs",
        description=(
            "A smaller version of Kandinsky ImageSR 2.0 (2 billion parameters instead of 4) that "
            "Kandinsky Lab released to run faster: it redraws a photo in one step, without a "
            "prompt, at the same size with more detail or enlarged 2× or 4×. It adds fine detail "
            "of its own, which is made up to fit the photo and not recovered from it, and it can "
            "change faces and lettering. In LocalSR's own test on a 16 GB AMD graphics card it "
            "was about 3 to 5 times as fast as the 4B model for results of 4 to 16 megapixels, "
            "with similar detail, but it invents more skin texture on faces. It works on the "
            "whole photo at once rather than in tiles, so the memory it needs grows with the "
            "result: about 6.5 GB of graphics memory for a small photo and about 10 GB for a "
            "4096-pixel result. Not on the CPU, DirectML, Intel or OpenVINO devices, and not for "
            "video. Q8 weights, 2.4 GB with the VAE: it needs a Mac with 24 GB of memory, 8 GB on "
            "NVIDIA CUDA or about 10 GB of free graphics memory on AMD ROCm."
        ),
        summary="Fast one-step diffusion for photos, 2B, Q8",
        family="kandinsky_imagesr_2_flash",
        engine_kind="kandinsky_sr",
        files=(
            ModelFile(
                role="transformer",
                filename="Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf",
                size_bytes=2_198_999_776,
                sha256="44cc74a132d8f06a570b2ec6954d8542772bf0b54e9314bf576a871991af80b9",
                download_url=(
                    f"{_KANDINSKY_FLASH_GGUF_BASE}/Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf"
                    "?download=true"
                ),
            ),
            _KANDINSKY_VAE,
        ),
        license_name="MIT AND Apache-2.0",
        author="Kandinsky Lab",
        source_url="https://github.com/kandinskylab/kandinsky-image-sr",
        # Cautious floors: a 24 GB Mac (no Mac run completed yet, lane 353), and an 8 GB card,
        # which fits the smallest result's BF16 need of about 6.8 GiB; cards without native BF16
        # compute in FP16 and are charged the same (core/kandinsky_sr._flash_resident_need,
        # checked against LocalSR's Radeon VII and T4 runs, lane 491). The need grows with the
        # result, so the engine checks each job's size against free memory.
        min_unified_memory_gb=24,
        min_vram_gb=8,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(1, 2, 4),
        parameters=("creativity", "fast_preview_decoder"),
        quantized=True,
        gpu_only=True,
        # At a 4096 px result: the release card's BF16 peak of 8.38 GiB on an H100
        # (https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash), and on a Mac that
        # plus LocalSR's margin and the CPU side of the result (about 10.9 GiB, rounded up).
        peak_memory_bytes=int(11.5 * _GIB),
        peak_vram_bytes=int(8.38 * _GIB),
        licenses=_KANDINSKY_FLASH_LICENSES,
    ),
    CatalogPhotoModel(
        model_id="vosr_2",
        detail=ModelDetail.GENERATIVE,
        name="VOSR 2.0 — Labs",
        description=(
            "Generative upscaling that keeps faces and text closer to the original than the "
            "other generative models. It can soften smooth skies and invent lettering on maps "
            "and dense diagrams. It keeps sensor noise. It needs a Mac with 16 GB of memory or "
            "a graphics card with 4 GB; small cards also need 8 GB of free RAM."
        ),
        summary="Generative upscaling for photos",
        family="vosr_2",
        engine_kind="vosr",
        files=(
            ModelFile(
                role="transformer",
                filename="ema_model.safetensors",
                size_bytes=5_576_385_424,
                sha256="bdcaa81e4c675b6074de643e27daafe73eb8125d4d0264d1bf30a004e9644b71",
                download_url=f"{_VOSR_BASE}/VOSR2/checkpoints/ema_model.safetensors?download=true",
            ),
            ModelFile(
                role="vae",
                filename="diffusion_pytorch_model.safetensors",
                size_bytes=178_418_892,
                sha256="1dd2c67f3f29734d48709513ed181d4f351966d76ba95f77a5cff8e1daf547fa",
                download_url=(
                    f"{_VOSR_BASE}/Qwen-Image-vae-2d/diffusion_pytorch_model.safetensors?download=true"
                ),
            ),
            ModelFile(
                role="encoder",
                filename="dinov2_vitl14_pretrain.pth",
                size_bytes=1_217_586_395,
                sha256="d5383ea8f4877b2472eb973e0fd72d557c7da5d3611bd527ceeb1d7162cbf428",
                download_url=(
                    f"{_VOSR_BASE}/torch_cache/checkpoints/dinov2_vitl14_pretrain.pth?download=true"
                ),
            ),
        ),
        license_name="Apache-2.0",
        author="Rongyuan Wu and the VOSR authors",
        source_url="https://github.com/cswry/VOSR",
        min_unified_memory_gb=16,
        min_vram_gb=4,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(2, 4),
        gpu_only=True,
        peak_memory_bytes=8 * _GIB,
        peak_vram_bytes=int(4.9 * _GIB),
        licenses=_VOSR_LICENSES,
    ),
    # Recover (Labs): SeedVR2-3B Q4 on one photo (core/seedvr2_photo.py). The files and the
    # folder are the video model's (seedvr2_3b_q4), so either download installs both.
    # Floors from the gate's measurements (seedvr2_photo.need_bytes): the smallest pass needs
    # 3.6 GiB free on CUDA and 4.0 GiB on ROCm with the reserve, so a 6 GB card; Macs keep
    # the video Labs floor of 16 GB. The peaks are one 2 MP pass.
    CatalogPhotoModel(
        model_id="seedvr2_recover_3b_q4",
        detail=ModelDetail.GENERATIVE,
        name="Recover (SeedVR2-3B Q4) — Labs",
        description=(
            "Restores damaged photos in one diffusion step: scratches, fading, blur and noise "
            "of old prints and scans, at the same size or enlarged 2× or 4×. In our blind "
            "comparison on 40 damaged scans, the full-precision SeedVR2-3B was preferred over "
            "LocalSR Photo M 33 times; the Q4 version used here was not part of that "
            "comparison. "
            "It draws fine detail of its own, so faces and small lettering can change. It "
            "runs the SeedVR2-3B Q4 video model on the photo and uses the same download, so "
            "with SeedVR2-3B Q4 installed there is nothing more to download; removing one "
            "removes both. Large results run in overlapping parts. Not on the CPU, DirectML, "
            "Intel or OpenVINO devices. It needs a Mac with 16 GB of memory or a graphics card "
            "with 6 GB. Measured for a 2 MP result once the model is loaded: about 20 seconds "
            "on a Tesla T4 and 43 seconds on a Radeon VII. On an M1 Pro with 16 GB, a whole "
            "1 MP result took about a minute and a 4 MP result about 3 minutes."
        ),
        summary="Restores damaged photos in one step",
        family="seedvr2_3b",
        engine_kind="seedvr2_photo",
        files=(_SEEDVR2_3B_Q4_DIT, _SEEDVR2_VAE),
        license_name="Apache-2.0",
        author="ByteDance Seed · cmeka · AInVFX",
        source_url="https://huggingface.co/AInVFX/SeedVR2_comfyUI",
        min_unified_memory_gb=16,
        min_vram_gb=6,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(1, 2, 4),
        quantized=True,
        gpu_only=True,
        peak_memory_bytes=int((5.0 + 2.3 * 2.0) * _GIB),
        peak_vram_bytes=int((3.3 + 1.1 * 2.0) * _GIB),
        licenses=(
            ComponentLicense(
                part="dit",
                license_name="Apache-2.0",
                holder="ByteDance Seed (Q4_K_M quantisation by cmeka)",
                url="https://huggingface.co/AInVFX/SeedVR2_comfyUI",
            ),
            ComponentLicense(
                part="vae",
                license_name="Apache-2.0",
                holder="ByteDance Seed",
                url="https://huggingface.co/numz/SeedVR2_comfyUI",
            ),
        ),
    ),
    CatalogPhotoModel(
        model_id="steppe_2_1_recursive_20m",
        detail=ModelDetail.GENERATIVE,
        name="Steppe 2.1 Recursive 20M — Labs",
        variant="Small",
        description=(
            "Enlarges a photo or transparent PNG 2× in one latent step with AyVAE-2D, or 4× by "
            "running the 2× pass twice. Opacity edges are upscaled together with the colour "
            "instead of stretched separately. Like the other generative models, it invents fine "
            "texture of its own, so small faces and fine lettering can change. Not on the CPU, "
            "DirectML, Intel or OpenVINO devices, and not for video. 20M weights, 404 MB with "
            "the shared 364 MB AyVAE-2D codec: it runs on Macs with 8 GB of memory and on "
            "graphics cards with 4 GB (when graphics memory is tight, offloading also needs at "
            "least 4 GB of free RAM)."
        ),
        summary="One-step latent upscaling for photos and transparent PNGs, 20M",
        family="steppe_2_1",
        engine_kind="steppe",
        files=(
            ModelFile(
                role="transformer",
                filename="steppe_ayvae_recursive_20M_1step.safetensors",
                size_bytes=40_582_800,
                sha256="8794280ca6dfe788d76ada9c1fdaf0386199199b22b7be95d83eeeeb35aad47e",
                download_url=(
                    f"{_STEPPE_BASE}/steppe_ayvae_recursive_20M_1step.safetensors?download=true"
                ),
            ),
            _STEPPE_AYVAE_2D,
        ),
        license_name="MIT",
        author="TensorForger",
        source_url="https://huggingface.co/TensorForger/Steppe-AyVAE-2D",
        min_unified_memory_gb=8,
        min_vram_gb=4,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(2, 4),
        parameters=(),
        quantized=False,
        gpu_only=True,
        peak_memory_bytes=int(2.2 * _GIB),
        peak_vram_bytes=int(1.8 * _GIB),
        licenses=_STEPPE_LICENSES,
    ),
    CatalogPhotoModel(
        model_id="steppe_2_1_recursive_100m",
        detail=ModelDetail.GENERATIVE,
        name="Steppe 2.1 Recursive 100M — Labs",
        variant="Medium",
        description=(
            "Enlarges a photo or transparent PNG 2× in one latent step with AyVAE-2D, or 4× by "
            "running the 2× pass twice. Opacity edges are upscaled together with the colour "
            "instead of stretched separately. The 100M model keeps cleaner edges and texture "
            "than 20M while still running quickly. Like the other generative models, it invents "
            "fine texture of its own, so small faces and fine lettering can change. Not on the "
            "CPU, DirectML, Intel or OpenVINO devices, and not for video. 100M weights, 569 MB "
            "with the shared 364 MB AyVAE-2D codec: it runs on Macs with 8 GB of memory and on "
            "graphics cards with 4 GB (when graphics memory is tight, offloading also needs at "
            "least 4 GB of free RAM)."
        ),
        summary="One-step latent upscaling for photos and transparent PNGs, 100M",
        family="steppe_2_1",
        engine_kind="steppe",
        files=(
            ModelFile(
                role="transformer",
                filename="steppe_ayvae_recursive_100M_1step.safetensors",
                size_bytes=205_144_008,
                sha256="4e29c6b974b3ad121a3ff4a9dfaeeeff27cfae0cbd25218654f080b620374e03",
                download_url=(
                    f"{_STEPPE_BASE}/steppe_ayvae_recursive_100M_1step.safetensors?download=true"
                ),
            ),
            _STEPPE_AYVAE_2D,
        ),
        license_name="MIT",
        author="TensorForger",
        source_url="https://huggingface.co/TensorForger/Steppe-AyVAE-2D",
        min_unified_memory_gb=8,
        min_vram_gb=4,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(2, 4),
        parameters=(),
        quantized=False,
        gpu_only=True,
        peak_memory_bytes=int(2.5 * _GIB),
        peak_vram_bytes=int(2.1 * _GIB),
        licenses=_STEPPE_LICENSES,
    ),
    CatalogPhotoModel(
        model_id="steppe_2_1_recursive_500m",
        detail=ModelDetail.GENERATIVE,
        name="Steppe 2.1 Recursive 500M — Labs",
        variant="Large",
        description=(
            "Enlarges a photo or transparent PNG 2× in one latent step with AyVAE-2D, or 4× by "
            "running the 2× pass twice. Opacity edges are upscaled together with the colour "
            "instead of stretched separately. The 500M model is the largest Recursive 2.1 "
            "checkpoint and reconstructs finer detail than 20M and 100M. Like the other "
            "generative models, it invents fine texture of its own, so small faces and fine "
            "lettering can change. Not on the CPU, DirectML, Intel or OpenVINO devices, and not "
            "for video. 500M weights, 1.37 GB with the shared 364 MB AyVAE-2D codec: it needs a "
            "Mac with 16 GB of memory or a graphics card with 4 GB (when graphics memory is "
            "tight, offloading also needs at least 4 GB of free RAM)."
        ),
        summary="One-step latent upscaling for photos and transparent PNGs, 500M",
        family="steppe_2_1",
        engine_kind="steppe",
        files=(
            ModelFile(
                role="transformer",
                filename="steppe_ayvae_recursive_500M_1step.safetensors",
                size_bytes=1_005_438_248,
                sha256="ff903012c9ff37b2bd5df817e070aa377e56099628e26e0887a22ff8806bf84c",
                download_url=(
                    f"{_STEPPE_BASE}/steppe_ayvae_recursive_500M_1step.safetensors?download=true"
                ),
            ),
            _STEPPE_AYVAE_2D,
        ),
        license_name="MIT",
        author="TensorForger",
        source_url="https://huggingface.co/TensorForger/Steppe-AyVAE-2D",
        min_unified_memory_gb=16,
        min_vram_gb=4,
        temporal_window=0,
        temporal_overlap=0,
        quality_tier=QualityTier.ULTRA,
        speed_tier=0,
        scales=(2, 4),
        parameters=(),
        quantized=False,
        gpu_only=True,
        peak_memory_bytes=int(3.7 * _GIB),
        peak_vram_bytes=int(3.2 * _GIB),
        licenses=_STEPPE_LICENSES,
    ),
)
PHOTO_CATALOG_BY_ID = {model.model_id: model for model in PHOTO_MODEL_CATALOG}


def bundle_digest(model: CatalogVideoModel) -> str | None:
    """SHA-256 of the compact JSON array of sorted lowercase file digests."""
    digests = sorted(file.sha256.lower() for file in model.files)
    if not digests or any(re.fullmatch(r"[0-9a-f]{64}", digest) is None for digest in digests):
        return None
    return hashlib.sha256(json.dumps(digests, separators=(",", ":")).encode("utf-8")).hexdigest()


class ModelStore:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root is not None else default_model_directory()
        self._verification_cache: dict[
            tuple[str, int, str], tuple[tuple[int, int, int, int, int], bool]
        ] = {}

    def path_for(self, model: CatalogModel) -> Path:
        return self.root / model.filename

    def is_installed(self, model: CatalogModel) -> bool:
        if model.availability == ModelAvailability.COMING_SOON:
            return False
        if not model.filename or model.size_bytes <= 0 or len(model.sha256) != 64:
            return False
        return self._verified_file(self.path_for(model), model.size_bytes, model.sha256)

    def bundle_dir_for(self, model: CatalogVideoModel) -> Path:
        return self.root / model.family

    def bundle_file_path(self, model: CatalogVideoModel, file: ModelFile) -> Path:
        return self.bundle_dir_for(model) / file.filename

    def is_bundle_file_installed(self, model: CatalogVideoModel, file: ModelFile) -> bool:
        return self._verified_file(self.bundle_file_path(model, file), file.size_bytes, file.sha256)

    def is_bundle_installed(self, model: CatalogVideoModel) -> bool:
        if model.availability == ModelAvailability.COMING_SOON or not model.files:
            return False
        for file in model.files:
            if not self.is_bundle_file_installed(model, file):
                return False
        return True

    def bundle_missing_bytes(self, model: CatalogVideoModel) -> int:
        """Bytes still missing on disk for ``model``, counting each destination file once."""
        if model.availability == ModelAvailability.COMING_SOON or not model.files:
            return 0
        seen: set[Path] = set()
        missing = 0
        for file in model.files:
            dest = self.bundle_file_path(model, file)
            if dest in seen:
                continue
            seen.add(dest)
            if not self.is_bundle_file_installed(model, file):
                missing += file.size_bytes
        return missing

    def _verified_file(self, path: Path, expected_size: int, expected_sha256: str) -> bool:
        """Verify installed model bytes, caching only while filesystem metadata is unchanged."""
        try:
            stat = path.stat()
            if not path.is_file() or stat.st_size != expected_size:
                return False
        except OSError:
            return False
        signature = file_stamp(stat)
        key = (os.fspath(path.absolute()), expected_size, expected_sha256.lower())
        cached = self._verification_cache.get(key)
        # Windows can give rapid same-size rewrites the same timestamps. Do
        # not reuse a verdict while the file is still in that timestamp window.
        settled = is_settled_file(stat)
        if settled and cached is not None and cached[0] == signature:
            return cached[1]
        verified = file_matches_checksum(path, expected_size, expected_sha256)
        if settled:
            self._verification_cache[key] = (signature, verified)
        else:
            # A verdict made inside the timestamp window must not become
            # reusable later if another rewrite happened before it settled.
            self._verification_cache.pop(key, None)
        return verified


_VERIFIED_FILE_HASHES: dict[str, tuple[tuple[int, int, int, int, int], str]] = {}
_VERIFIED_HASHES_LOCK = threading.Lock()
# One lock per file being hashed, so concurrent callers hash it once (guarded by the lock above).
_HASHING_FILES: dict[str, threading.Lock] = {}


def file_stamp(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    """Filesystem metadata stamp for detecting file replacements or touches."""
    return (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino, stat.st_dev)


def is_settled_file(stat: os.stat_result) -> bool:
    """True once the file has been untouched past rapid-rewrite timestamp granularity."""
    return time.time_ns() - max(stat.st_mtime_ns, stat.st_ctime_ns) > 2_000_000_000


def cached_file_sha256(path: str | Path) -> str:
    """Return a file's SHA-256 hex digest, reusing a verified settled entry in this process."""
    candidate = Path(path)
    stat = candidate.stat()
    key = os.fspath(candidate.resolve())
    stamp = file_stamp(stat)
    settled = is_settled_file(stat)
    with _VERIFIED_HASHES_LOCK:
        cached = _VERIFIED_FILE_HASHES.get(key)
        if settled and cached is not None and cached[0] == stamp:
            return cached[1]
        if not settled:
            _VERIFIED_FILE_HASHES.pop(key, None)
    digest = file_sha256(candidate)
    with _VERIFIED_HASHES_LOCK:
        if settled:
            _VERIFIED_FILE_HASHES[key] = (stamp, digest)
        else:
            _VERIFIED_FILE_HASHES.pop(key, None)
    return digest


def verify_file_checksum(
    path: str | Path,
    expected_sha256: str,
    *,
    expected_size: int | None = None,
    on_block=None,
) -> bool:
    """Verify a file's SHA-256 (and optional size), reusing a settled match for its stamp.

    ``on_block(n)`` is called after each block read (``n`` bytes) while the file is hashed,
    and about five times a second while another thread hashes the same file; it may raise
    (InterruptedError on cancel). Threads asking for one file at the same time hash it once.
    """
    candidate = Path(path)
    try:
        stat = candidate.stat()
        if not candidate.is_file():
            return False
        if expected_size is not None and stat.st_size != expected_size:
            return False
    except OSError:
        return False
    key = os.fspath(candidate.resolve())
    stamp = file_stamp(stat)
    settled = is_settled_file(stat)
    expected = expected_sha256.lower()

    def cached_verdict() -> bool | None:
        with _VERIFIED_HASHES_LOCK:
            cached = _VERIFIED_FILE_HASHES.get(key)
            if settled and cached is not None and cached[0] == stamp:
                return cached[1] == expected
            if not settled:
                _VERIFIED_FILE_HASHES.pop(key, None)
        return None

    verdict = cached_verdict()
    if verdict is not None:
        return verdict
    with _VERIFIED_HASHES_LOCK:
        in_flight = _HASHING_FILES.setdefault(key, threading.Lock())
    while not in_flight.acquire(timeout=0.2):
        if on_block is not None:
            on_block(0)
    try:
        # Another thread may have hashed it while this one waited.
        verdict = cached_verdict()
        if verdict is not None:
            return verdict
        try:
            actual = file_sha256(candidate, on_block=on_block)
        except InterruptedError:
            raise
        except OSError:
            return False
        matched = actual == expected
        with _VERIFIED_HASHES_LOCK:
            if settled and matched:
                _VERIFIED_FILE_HASHES[key] = (stamp, actual)
            else:
                _VERIFIED_FILE_HASHES.pop(key, None)
        return matched
    finally:
        in_flight.release()


def file_sha256(path: str | Path, chunk_size: int = 4 * 1024 * 1024, on_block=None) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            digest.update(chunk)
            if on_block is not None:
                on_block(len(chunk))
    return digest.hexdigest()


def file_matches_checksum(path: str | Path, expected_size: int, expected_sha256: str) -> bool:
    candidate = Path(path)
    try:
        if not candidate.is_file() or candidate.stat().st_size != expected_size:
            return False
        return file_sha256(candidate) == expected_sha256.lower()
    except OSError:
        return False


class ModelDownloadError(RuntimeError):
    pass


class ModelDownloadCancelled(ModelDownloadError):
    pass


def _HttpsOnlyRedirectHandler():
    """Build an HTTPS-only redirect handler on first download, keeping urllib off startup."""
    import urllib.request
    from urllib.parse import urlparse

    class _Handler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if urlparse(newurl).scheme != "https":
                raise ModelDownloadError("Model download redirect left HTTPS.")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    return _Handler()


def _valid_content_range(value: str | None, offset: int, expected_size: int) -> bool:
    if not value or not value.startswith("bytes "):
        return False
    range_part, sep, total_part = value[len("bytes ") :].partition("/")
    if not sep:
        return False
    start_part, sep, end_part = range_part.partition("-")
    if not sep or not (start_part.isdigit() and end_part.isdigit() and total_part.isdigit()):
        return False
    start, end, total = int(start_part), int(end_part), int(total_part)
    return start == offset and start <= end < expected_size and total == expected_size


def _raise_for_storage_os_error(error: OSError) -> None:
    if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        raise ModelDownloadError(
            "Not enough disk space to finish downloading the model."
        ) from error
    if isinstance(error, PermissionError) or error.errno in (
        errno.EACCES,
        errno.EPERM,
        getattr(errno, "EROFS", -1),
    ):
        raise ModelDownloadError(
            "Cannot write to the model folder. Check its permissions or choose another folder."
        ) from error
    if error.errno in (errno.ENOENT, errno.ENOTDIR):
        raise ModelDownloadError("The model folder is unavailable.") from error


def _open_download(request: "urllib.request.Request", timeout: float) -> BinaryIO:
    import urllib.request
    from urllib.parse import urlparse

    if urlparse(request.full_url).scheme != "https":
        raise ModelDownloadError("Model downloads require HTTPS.")
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    # B310 is safe here because both the initial URL and every redirect require HTTPS above.
    return opener.open(request, timeout=timeout)  # nosec B310


def download_model(
    model: CatalogModel,
    destination: str | Path,
    progress_callback=None,
    cancel_event: threading.Event | None = None,
    opener=None,
    chunk_size: int = 1024 * 1024,
    max_attempts: int = 4,
    retry_wait_seconds: float = 2.0,
    max_seconds: float | None = None,
) -> Path:
    """Download with pinned SHA-256 verification, resume, and retries.

    A transient network failure (read timeout, dropped connection) keeps the
    partial file and retries with an HTTP Range request, so a multi-gigabyte
    download survives an unreliable connection. Cancellation also keeps the
    partial, letting a later attempt resume. Only a verification failure
    removes the partial; the final file appears atomically via os.replace.

    No more than the pinned size is ever written: a response that would exceed
    it is refused and its partial removed. The whole call, retries included,
    is limited to ``max_seconds`` (by default 30 minutes, or the time the
    pinned size needs at 50 kB/s if longer), so a server that only trickles
    bytes cannot hold it forever; the partial then stays for a later resume.
    """
    if getattr(model, "availability", ModelAvailability.AVAILABLE) == ModelAvailability.COMING_SOON:
        raise ModelDownloadError(coming_soon_error_message(model))
    if f"/{UNSET_REVISION}/" in model.download_url:
        raise ModelDownloadError(f"{model.name} is not available for download yet in this build.")
    if not model.download_url or model.size_bytes <= 0 or len(model.sha256) != 64:
        name = getattr(model, "name", getattr(model, "filename", "This model"))
        raise ModelDownloadError(f"{name} is not available for download yet in this build.")
    destination = Path(destination)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        _raise_for_storage_os_error(error)
        raise ModelDownloadError(f"Cannot prepare model folder: {error}") from error

    partial_path = destination.with_name(f"{destination.name}.part")
    try:
        # A resumed download only needs room for what is still missing.
        kept = min(partial_path.stat().st_size, model.size_bytes) if partial_path.is_file() else 0
    except OSError:
        kept = 0
    required_disk = int((model.size_bytes - kept) * 1.15)
    try:
        available_disk = available_bytes(destination.parent)
    except OSError as error:
        _raise_for_storage_os_error(error)
        raise ModelDownloadError(f"Cannot check disk space in model folder: {error}") from error
    if available_disk < required_disk:
        raise ModelDownloadError(
            f"Not enough disk space. Need about {required_disk / 1_000_000:.0f} MB, "
            f"but only {available_disk / 1_000_000:.0f} MB is free."
        )

    open_request = opener or _open_download
    deadline = time.monotonic() + (
        max_seconds if max_seconds is not None else max(1800.0, model.size_bytes / 50_000)
    )

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise ModelDownloadCancelled("Model download cancelled.")

    def check_time() -> None:
        if time.monotonic() > deadline:
            raise ModelDownloadError(
                "The model download took too long and was stopped. "
                "Check the connection and try again; the part already received is kept."
            )

    def limit_wait(response) -> None:
        """Keep the next socket wait within the time left (best effort on the raw socket)."""
        remaining = max(deadline - time.monotonic(), 0.05)
        try:
            response.fp.raw._sock.settimeout(min(15.0, remaining))
        except AttributeError:
            pass

    import urllib.error
    import urllib.request

    attempts = 0
    last_error: Exception | None = None
    restarted_after_416 = False
    while attempts < max_attempts:
        attempts += 1
        check_cancel()
        check_time()

        try:
            offset = partial_path.stat().st_size if partial_path.is_file() else 0
        except OSError:
            offset = 0
        if offset == model.size_bytes and partial_path.is_file():
            hasher = hashlib.sha256()
            with partial_path.open("rb") as completed:
                while block := completed.read(chunk_size):
                    check_cancel()
                    hasher.update(block)
            if hasher.hexdigest() == model.sha256:
                os.replace(partial_path, destination)
                return destination
            partial_path.unlink()
            offset = 0
        if offset > model.size_bytes:
            try:
                partial_path.unlink()
            except FileNotFoundError:
                pass
            offset = 0

        headers = {"User-Agent": f"LocalSR (+{PROJECT_URL})"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(model.download_url, headers=headers)

        oversized = False
        invalid_range = False
        try:
            with (
                open_request(request, timeout=15.0) as response,
                partial_path.open("ab" if offset else "wb") as output,
            ):
                status = getattr(response, "status", 206 if offset else 200)
                if offset and status == 206:
                    resp_headers = getattr(response, "headers", None)
                    if resp_headers is not None and not _valid_content_range(
                        resp_headers.get("Content-Range"), offset, model.size_bytes
                    ):
                        invalid_range = True
                if not invalid_range:
                    if offset and status != 206:
                        # The server ignored the Range request; start over.
                        output.seek(0)
                        output.truncate()
                        offset = 0
                    downloaded = offset
                    if progress_callback is not None:
                        progress_callback(downloaded, model.size_bytes)
                    while True:
                        check_cancel()
                        check_time()
                        # read1 returns what one socket wait delivers; read(n) would wait for n
                        # bytes in total, so a trickle could hold it far past the deadline.
                        limit_wait(response)
                        reader = getattr(response, "read1", None) or response.read
                        chunk = reader(chunk_size)
                        if not chunk:
                            break
                        if downloaded + len(chunk) > model.size_bytes:
                            oversized = True
                            break
                        output.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback is not None:
                            progress_callback(downloaded, model.size_bytes)
        except ModelDownloadError:
            raise
        except (OSError, urllib.error.URLError) as error:
            if isinstance(error, urllib.error.HTTPError):
                if error.code == 416 and offset:
                    partial_path.unlink(missing_ok=True)
                    if not restarted_after_416:
                        restarted_after_416 = True
                        attempts -= 1
                        continue
                if error.code not in (408, 429) and not (500 <= error.code < 600):
                    raise ModelDownloadError(
                        f"Model server returned HTTP {error.code} {error.reason}."
                    ) from error
            elif not isinstance(error, urllib.error.URLError):
                _raise_for_storage_os_error(error)
            last_error = error
            if attempts >= max_attempts:
                break
            waited = 0.0
            while waited < retry_wait_seconds * attempts:
                check_cancel()
                time.sleep(min(0.2, retry_wait_seconds))
                waited += 0.2
            continue

        if invalid_range:
            partial_path.unlink(missing_ok=True)
            raise ModelDownloadError(
                "Model server returned an invalid resume range. The partial file was removed."
            )
        if oversized:
            # Closed above, so the partial can go on every platform.
            partial_path.unlink(missing_ok=True)
            raise ModelDownloadError(
                f"Download produced more than the expected {model.size_bytes:,} bytes. "
                "The file was removed."
            )
        if downloaded < model.size_bytes:
            # The connection ended early without an exception; resume after backoff.
            last_error = ModelDownloadError(
                f"Incomplete model download: received {downloaded:,} of {model.size_bytes:,} bytes."
            )
            if attempts >= max_attempts:
                break
            waited = 0.0
            while waited < retry_wait_seconds * attempts:
                check_cancel()
                time.sleep(min(0.2, retry_wait_seconds))
                waited += 0.2
            continue
        hasher = hashlib.sha256()
        with partial_path.open("rb") as completed:
            while True:
                check_cancel()
                block = completed.read(chunk_size)
                if not block:
                    break
                hasher.update(block)
        if hasher.hexdigest() != model.sha256:
            try:
                partial_path.unlink()
            except FileNotFoundError:
                pass
            raise ModelDownloadError(
                "Downloaded model failed SHA-256 verification. The untrusted file was removed."
            )

        os.replace(partial_path, destination)
        return destination

    message = (
        f"Could not download model: {last_error}" if last_error else "Could not download model."
    )
    if isinstance(last_error, ModelDownloadError):
        raise last_error
    raise ModelDownloadError(message) from last_error

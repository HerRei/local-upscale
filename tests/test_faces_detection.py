"""Faces: the real detector and landmarks on public-domain photographs.

The photographs are downscaled copies of Wikimedia Commons files in the public domain or CC0
(`tests/fixtures/faces/sources.json` records page, title, licence and creator of each). The
detector files are the pinned Face Landmarker bundle: set LOCALSR_FACE_BUNDLE to a copy, or let the
test download it once through LocalSR's pinned downloader; without either these tests are skipped.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from localsr.core.faces.align import align_face
from localsr.core.faces.landmarks import FaceLandmarker
from localsr.core.faces.restore import FaceSettings, find_faces, restore_faces

FIXTURES = Path(__file__).parent / "fixtures" / "faces"


@pytest.fixture(scope="module")
def bundle(tmp_path_factory) -> Path:
    from localsr.core.model_catalog import FACE_DETECTOR_MODEL, download_model

    given = os.environ.get("LOCALSR_FACE_BUNDLE")
    if given and Path(given).is_file():
        path = Path(given)
    else:
        path = tmp_path_factory.mktemp("bundle") / FACE_DETECTOR_MODEL.filename
        try:
            download_model(FACE_DETECTOR_MODEL, path, max_seconds=90.0)
        except Exception as error:  # noqa: BLE001 - offline machine
            pytest.skip(f"the face detector bundle is not available: {error}")
    import hashlib

    assert hashlib.sha256(path.read_bytes()).hexdigest() == FACE_DETECTOR_MODEL.sha256
    return path


@pytest.fixture(scope="module")
def landmarker(bundle) -> FaceLandmarker:
    return FaceLandmarker(bundle)


def _load(name: str) -> np.ndarray:
    import cv2

    bgr = cv2.imread(str(FIXTURES / name))
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0


def test_every_fixture_photograph_records_a_public_domain_or_cc0_source():
    sources = json.loads((FIXTURES / "sources.json").read_text())
    assert {item["file"] for item in sources} == {p.name for p in FIXTURES.glob("*.jpg")}
    for item in sources:
        assert item["licence"] in {"Public domain", "CC0"}
        assert item["commons_page"].startswith("https://commons.wikimedia.org/wiki/")
        assert item["original_sha256"] and item["title"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("single_portrait.jpg", 1),
        ("two_faces.jpg", 2),
        ("two_faces_colour.jpg", 2),
        ("four_children.jpg", 4),
        # A daguerreotype of a dog: the mesh network scores it below the presence limit.
        ("no_face_dog.jpg", 0),
    ],
)
def test_the_faces_of_a_photograph_are_found_and_nothing_else(landmarker, name, expected):
    faces = find_faces(landmarker, _load(name), FaceSettings())
    assert len(faces) == expected


def test_many_small_faces_in_a_group_photograph_are_found(landmarker):
    faces = find_faces(landmarker, _load("group_small_faces.jpg"), FaceSettings())
    assert 17 <= len(faces) <= 23
    # Largest first, none below the size limit.
    sizes = [face.eye_distance for face in faces]
    assert sizes == sorted(sizes, reverse=True) and sizes[-1] >= 20.0


def test_the_five_points_are_where_a_face_has_them(landmarker):
    (face,) = find_faces(landmarker, _load("single_portrait.jpg"), FaceSettings())
    left_eye, right_eye, nose, mouth_left, mouth_right = face.five
    assert left_eye[0] < nose[0] < right_eye[0]
    assert mouth_left[0] < nose[0] < mouth_right[0]
    assert nose[1] > max(left_eye[1], right_eye[1]) and mouth_left[1] > nose[1]
    # The eyes are close to level in an upright portrait, and the mouth is narrower than the
    # eye line is wide by roughly the template's ratio (0.89).
    assert abs(left_eye[1] - right_eye[1]) < 0.12 * face.eye_distance
    ratio = float(np.linalg.norm(mouth_right - mouth_left)) / face.eye_distance
    assert 0.7 < ratio < 1.1
    # They sit inside the detector's box.
    x, y, w, h = face.box
    assert all(x <= px <= x + w and y <= py <= y + h for px, py in face.five)


def test_the_five_points_follow_the_photograph_when_it_is_enlarged_and_turned(landmarker):
    import cv2

    photo = _load("single_portrait.jpg")
    (base,) = find_faces(landmarker, photo, FaceSettings())
    height, width = photo.shape[:2]
    # Enlarged 1.6 times.
    big = cv2.resize(photo, None, fx=1.6, fy=1.6, interpolation=cv2.INTER_CUBIC)
    (face,) = find_faces(landmarker, np.clip(big, 0, 1), FaceSettings())
    error = np.linalg.norm(face.five / 1.6 - base.five, axis=1).mean() / base.eye_distance
    assert error < 0.08
    # Turned by 20 degrees about the picture's centre.
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), 20.0, 1.0)
    turned = cv2.warpAffine(photo, matrix, (width, height), borderMode=cv2.BORDER_REFLECT)
    (face,) = find_faces(landmarker, turned, FaceSettings())
    expected = base.five @ matrix[:, :2].T + matrix[:, 2]
    assert np.linalg.norm(face.five - expected, axis=1).mean() / base.eye_distance < 0.1


def test_the_models_change_lands_on_every_found_face_and_nowhere_else(landmarker):
    photo = _load("two_faces.jpg")
    faces = find_faces(landmarker, photo, FaceSettings())
    texture = 0.06 * np.sign(np.sin(np.arange(512) * 1.9))[None, None, :, None]
    out, report = restore_faces(
        photo, faces, lambda crops: np.clip(crops + texture, 0, 1), FaceSettings()
    )
    assert report.restored == 2
    changed = np.abs(out - photo).max(axis=2) > 1e-4
    for face in faces:
        cx, cy = (int(v) for v in face.five.mean(axis=0))
        reach = int(face.eye_distance * 0.8)
        assert changed[cy - reach : cy + reach, cx - reach : cx + reach].mean() > 0.2
    # The top fifth of the picture, far from both faces, is exactly as it was.
    assert not changed[: photo.shape[0] // 8].any()


def test_the_aligned_crop_of_a_found_face_has_the_face_where_the_model_expects_it(landmarker):
    (face,) = find_faces(landmarker, _load("single_portrait.jpg"), FaceSettings())
    crop = align_face(_load("single_portrait.jpg"), face.five)
    assert crop is not None
    # The detector, shown the aligned crop, finds the face centred as it was in the training crops.
    import cv2

    small = cv2.resize(crop.crop, (256, 256), interpolation=cv2.INTER_AREA)
    ((x, y, w, h), _keypoints, score) = max(landmarker.detect_boxes(small), key=lambda d: d[2])
    assert score > 0.8 and abs(x + w / 2 - 128) < 25 and abs(y + h / 2 - 140) < 30


def test_the_five_points_agree_with_the_mediapipe_pipeline_the_model_was_trained_with(landmarker):
    """MediaPipe's own FaceLandmarker (recorded in `mediapipe_reference.json`) gave the training
    alignment its points; ours differ by a few percent of the eye distance, less than the shift
    the face model saw as augmentation (2.5 % of the crop)."""
    reference = json.loads((FIXTURES / "mediapipe_reference.json").read_text())["fixtures"]
    checked = 0
    for name, record in reference.items():
        faces = find_faces(landmarker, _load(name), FaceSettings())
        for expected in record["faces"]:
            expected = np.array(expected)
            nearest = min(
                faces,
                key=lambda f: float(np.linalg.norm(f.five.mean(axis=0) - expected.mean(axis=0))),
            )
            error = np.linalg.norm(nearest.five - expected, axis=1).mean() / nearest.eye_distance
            assert error < 0.08, (name, error)
            checked += 1
    assert checked >= 3


def test_small_faces_that_mediapipes_single_pass_misses_are_found_by_the_window_search(
    landmarker,
):
    """The same detector sees a 128 px square, so MediaPipe finds no face in the children's
    daguerreotype (eyes 25 to 30 px apart); the window search finds all four."""
    reference = json.loads((FIXTURES / "mediapipe_reference.json").read_text())["fixtures"]
    assert reference["four_children.jpg"]["faces"] == []
    assert len(find_faces(landmarker, _load("four_children.jpg"), FaceSettings())) == 4


def test_default_detection_threshold_drops_weak_candidates_and_honours_explicit_override():
    """The default detector threshold is 0.7 across detect_boxes, candidates and detect: weak
    candidates such as 0.67 are dropped unless a lower threshold is passed explicitly."""
    import math

    from localsr.core.faces import landmarks as lm

    assert lm._DETECT_THRESHOLD == pytest.approx(0.7)

    class _FakeDetector:
        def __init__(self, entries: list[tuple[int, float]]) -> None:
            self._entries = entries

        def setInput(self, _blob) -> None:  # noqa: N802 - cv2.dnn.Net interface
            pass

        def forward(self, names):
            count = len(lm._ANCHORS)
            regressors = np.zeros((1, count, 16), dtype=np.float32)
            classificators = np.full((1, count, 1), -20.0, dtype=np.float32)
            for idx, score in self._entries:
                classificators[0, idx, 0] = math.log(score / (1.0 - score))
                regressors[0, idx, 2:4] = 48.0  # 48 px box in 128 px detector coords
                regressors[0, idx, 4:8] = [-10.0, -6.0, 10.0, -6.0]
            out = {"regressors": regressors, "classificators": classificators}
            return [out[name] for name in names]

    # Two anchors in opposite corners of the 16x16 stride-8 grid so NMS keeps them separate.
    fake = lm.FaceLandmarker.__new__(lm.FaceLandmarker)
    fake._detector = _FakeDetector([(0, 0.67), (510, 0.72)])
    fake._detector_outputs = ("regressors", "classificators")

    def _fake_face_from_box(_rgb, box, keypoints, score):
        eye_l, eye_r = keypoints[0], keypoints[1]
        five = np.array([eye_l, eye_r, (eye_l + eye_r) / 2, eye_l, eye_r], dtype=np.float32)
        return lm.DetectedFace(box=box, score=score, five=five, mesh=None)

    fake.face_from_box = _fake_face_from_box

    image = np.zeros((128, 128, 3), dtype=np.uint8)
    for found in (
        fake.detect_boxes(image),
        fake.candidates(image, min_face=32.0),
    ):
        assert len(found) == 1
        assert found[0][2] == pytest.approx(0.72, abs=1e-4)

    default_faces = fake.detect(image, min_face=32.0, refine=False)
    assert len(default_faces) == 1
    assert default_faces[0].score == pytest.approx(0.72, abs=1e-4)

    # An explicit threshold override still returns the 0.67 candidate.
    assert len(fake.detect_boxes(image, threshold=0.5)) == 2
    assert len(fake.candidates(image, min_face=32.0, threshold=0.5)) == 2
    assert len(fake.detect(image, min_face=32.0, threshold=0.5, refine=False)) == 2

    # Overlapping [0.5, 0.7) support anchors still participate in weighted NMS around a kept peak,
    # preserving the exact box placement of 0.5-threshold NMS.
    class _ClusterDetector(_FakeDetector):
        def forward(self, names):
            out = dict(zip(names, super().forward(names), strict=True))
            # Shift the supporting neighbour (anchor 511, same cell as 510) by +4 px in x.
            out["regressors"][0, 511, 0] = 4.0
            return [out[name] for name in names]

    fake._detector = _ClusterDetector([(0, 0.67), (510, 0.85), (511, 0.60)])
    (box_at_07,) = fake.detect_boxes(image)
    boxes_at_05 = fake.detect_boxes(image, threshold=0.5)
    assert box_at_07[2] == pytest.approx(0.85, abs=1e-4)
    assert box_at_07[0] == pytest.approx(boxes_at_05[0][0], abs=1e-4)


def test_diagnosis_path_drops_illustration_false_positive_and_keeps_antique_portraits(landmarker):
    """At the 0.7 default, diagnosis's single-pass detect(..., refine=False) no longer fires on
    the Tenniel illustration (scored 0.676 at 0.5) while keeping all seven antique portraits."""
    import cv2

    from localsr.core.diagnosis import VIEW_MAX_EDGE

    bw_dir = Path(__file__).parent / "fixtures" / "content_bw"
    sources = json.loads((bw_dir / "sources.json").read_text(encoding="utf-8"))

    def _diagnosis_faces(path: Path):
        rgb = cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2RGB)
        ih, iw = rgb.shape[:2]
        if max(ih, iw) > VIEW_MAX_EDGE:
            scale = VIEW_MAX_EDGE / float(max(ih, iw))
            rgb = cv2.resize(
                rgb,
                (max(1, round(iw * scale)), max(1, round(ih * scale))),
                interpolation=cv2.INTER_AREA,
            )
        vh, vw = rgb.shape[:2]
        return landmarker.detect(rgb, min_face=max(24.0, 0.035 * max(vh, vw)), refine=False)

    assert _diagnosis_faces(bw_dir / "tenniel_alice_1871.jpg") == []

    portraits = [bw_dir / item["file"] for item in sources if item["kind"] == "portrait"]
    assert len(portraits) == 7
    for portrait in portraits:
        assert len(_diagnosis_faces(portrait)) >= 1, portrait.name

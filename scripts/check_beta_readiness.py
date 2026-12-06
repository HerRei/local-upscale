#!/usr/bin/env python3
"""Validate and summarize the explicit public-beta gate register."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_STATUSES = {
    "automated-pass",
    "manual-pass",
    "waiting-credentials",
    "decision-required",
    "manual-required",
    "external-clarification",
    "labs",
}
UNRESOLVED_STATUSES = ALLOWED_STATUSES - {"automated-pass", "manual-pass"}


def blocks_release(gate: dict) -> bool:
    return gate["blocking"] and gate["status"] in UNRESOLVED_STATUSES


def _pending_diagnosis_download_url(catalog: str) -> str | None:
    """Return PENDING_DIAGNOSIS_MODEL's download_url literal if defined in ``catalog``."""
    tree = ast.parse(catalog)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "PENDING_DIAGNOSIS_MODEL"
            for target in node.targets
        ):
            if isinstance(node.value, ast.Call):
                for kw in node.value.keywords:
                    if kw.arg == "download_url":
                        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            return kw.value.value
                        return ""
            return ""
    return None


def hosted_file_blockers(root: Path = ROOT) -> list[str]:
    """Release blockers that live in the code, not in the register: the Reflections files
    (WindowSeat) are fetched at LOCALSR_MODELS_REVISION and the Qwen Image Edit 2511 Small file at
    QWEN_SMALL_REVISION, each the commit of the upload to HerRei/localsr-models; while one is
    unset the catalog's URLs for those files point nowhere. The same holds for the Faces model
    (FACES_MODEL_REVISION in src/localsr/core/model_catalog.py): until the model is hosted, no
    release ships with an unset download revision. Likewise, the v7 diagnosis model
    (PENDING_DIAGNOSIS_MODEL in src/localsr/core/model_catalog.py, hybrid: network noise + rules
    JPEG; shipped against the real gates with gate 7.1 staying a target for the next model and
    noise suggestions gated on calibration's `sure` confidence) keeps download_url empty until
    it is uploaded on release day."""
    path = root / "scripts" / "refresh_edit_catalog.py"
    spec = importlib.util.spec_from_file_location("_readiness_refresh_edit_catalog", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    original = sys.path[:]
    try:
        sys.path.insert(0, str(path.parent))
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = original
        sys.modules.pop(spec.name, None)
    blockers = []
    if not re.fullmatch(r"[0-9a-f]{40}", str(module.LOCALSR_MODELS_REVISION)):
        blockers.append(
            "hosted-windowseat-files: LOCALSR_MODELS_REVISION in scripts/refresh_edit_catalog.py is "
            "unset. Set it to the commit of HerRei/localsr-models that holds windowseat/, then run "
            "the script."
        )
    if not re.fullmatch(r"[0-9a-f]{40}", str(module.QWEN_SMALL_REVISION)):
        blockers.append(
            "hosted-qwen-small-file: QWEN_SMALL_REVISION in scripts/refresh_edit_catalog.py is "
            "unset. Set it to the commit of HerRei/localsr-models that holds "
            "qwen-image-edit-2511/qwen16-M-imat.gguf, then run the script."
        )
    catalog = (root / "src" / "localsr" / "core" / "model_catalog.py").read_text(encoding="utf-8")
    found = re.search(r'^FACES_MODEL_REVISION = (?:"([^"]*)"|(\w+))', catalog, re.MULTILINE)
    # `FACES_MODEL_REVISION = UNSET_REVISION` (or `"revision-not-set"`) is the unset state;
    # a release tag (`v1`) on HerRei/localsr-app-models or a 40-hex commit satisfies the check.
    if found is None or not re.fullmatch(r"([0-9a-f]{40}|v\d+(?:\.\d+)*)", found.group(1) or ""):
        blockers.append(
            "hosted-faces-model: FACES_MODEL_REVISION in src/localsr/core/model_catalog.py is "
            "unset. Host localsr_faces_x1.safetensors in HerRei/localsr-app-models and set "
            "FACES_MODEL_REVISION before release."
        )
    v2_found = re.search(r'^LOCALSR_MODELS_V2_RELEASE = (?:"([^"]*)"|(\w+))', catalog, re.MULTILINE)
    if v2_found is not None:
        v2_val = v2_found.group(1) or ""
        if not v2_val or v2_val == "revision-not-set":
            blockers.append(
                "hosted-own-sr-v2-models: LOCALSR_MODELS_V2_RELEASE in "
                "src/localsr/core/model_catalog.py is unset. Publish HerRei/localsr-models "
                "release v2 (Anime S and Illustration S) and set LOCALSR_MODELS_V2_RELEASE "
                "to that tag before release."
            )
    vintage_found = re.search(
        r'^LOCALSR_VINTAGE_MODELS_RELEASE = (?:"([^"]*)"|(\w+))', catalog, re.MULTILINE
    )
    if vintage_found is not None:
        vintage_val = vintage_found.group(1) or ""
        if not vintage_val or vintage_val == "revision-not-set":
            blockers.append(
                "hosted-vintage-models: LOCALSR_VINTAGE_MODELS_RELEASE in "
                "src/localsr/core/model_catalog.py is unset while Film S/M and Old Video S/M "
                "await their blind-test gates. Publish the winning checkpoints (or remove "
                "unshipped entries from MODEL_CATALOG) before release."
            )
    # Autopilot v1 ships with diagnosis model v7 (hybrid: network noise + rules JPEG), judged by
    # the real gates (PolyU AUROC 0.94, clean 45/45, JPEG Spearman 0.92); gate 7.1 (synthetic
    # noise 0.81 vs 0.9) stays a target for the next model, and noise suggestions are only offered
    # at calibration's `sure` confidence (53.7% fit / 58% held-out found, 1.2% / 0% clean false,
    # 0/8 PolyU noisy clear/strong sure). download_url stays empty until uploaded on release day.
    diagnosis_url = _pending_diagnosis_download_url(catalog)
    if diagnosis_url is not None and (
        not diagnosis_url.startswith("https://") or "revision-not-set" in diagnosis_url
    ):
        blockers.append(
            "hosted-diagnosis-model: PENDING_DIAGNOSIS_MODEL in src/localsr/core/model_catalog.py "
            "has no hosted download_url yet. Upload localsr_diagnosis_v2 (onnx + card + "
            "calibration) to HerRei/localsr-models and fill its download_url."
        )
    # The autopilot's suggestion table ships with the app; the pilot prior says "measured": false
    # until the plan search has run (scripts/export_autopilot.py, which the Mac release script
    # also checks with --release-check). A tree without the table has nothing to refuse.
    table_path = root / "desktop" / "src-tauri" / "resources" / "autopilot.json"
    if table_path.is_file():
        table = json.loads(table_path.read_text(encoding="utf-8"))
        if table.get("measured") is not True:
            blockers.append(
                "measured-autopilot-table: desktop/src-tauri/resources/autopilot.json is not "
                'measured yet ("measured": false). Run the plan search (scripts/autopilot_search.py) '
                "and export its table with scripts/export_autopilot.py before a release."
            )
    return blockers


def validate(path: Path, root: Path = ROOT) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    with (root / "pyproject.toml").open("rb") as stream:
        version = str(tomllib.load(stream)["project"]["version"])
    if data.get("schema_version") != 2:
        raise ValueError("beta-readiness schema_version must be 2")
    if data.get("release") != version:
        raise ValueError("beta-readiness release does not match pyproject.toml")
    gates = data.get("gates")
    if not isinstance(gates, list) or not gates:
        raise ValueError("beta-readiness gates must be a non-empty list")
    ids: set[str] = set()
    unresolved = 0
    for gate in gates:
        if not isinstance(gate, dict):
            raise ValueError("each beta-readiness gate must be an object")
        gate_id = gate.get("id")
        if not isinstance(gate_id, str) or not gate_id or gate_id in ids:
            raise ValueError(f"invalid or duplicate beta-readiness gate id: {gate_id!r}")
        ids.add(gate_id)
        status = gate.get("status")
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"{gate_id}: unsupported status {status!r}")
        if not isinstance(gate.get("blocking"), bool):
            raise ValueError(f"{gate_id}: blocking must be a boolean")
        if not isinstance(gate.get("scope"), str) or not gate["scope"].strip():
            raise ValueError(f"{gate_id}: scope must be non-empty")
        if status == "manual-pass" and (
            not isinstance(gate.get("evidence"), str) or not gate["evidence"].strip()
        ):
            raise ValueError(f"{gate_id}: manual-pass requires an evidence reference")
        if blocks_release(gate):
            unresolved += 1
        for field in ("summary", "next_action"):
            if not isinstance(gate.get(field), str) or not gate[field].strip():
                raise ValueError(f"{gate_id}: {field} must be non-empty")
    declared_ready = data.get("beta_ready")
    if not isinstance(declared_ready, bool):
        raise ValueError("beta_ready must be a boolean")
    if declared_ready != (unresolved == 0):
        raise ValueError("beta_ready disagrees with unresolved gate statuses")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--require-beta-ready", action="store_true")
    args = parser.parse_args()
    path = args.path
    if path is None:
        path = ROOT / "ci" / "public-beta-readiness.json"
    data = validate(path)
    gates = data["gates"]
    unresolved = [gate for gate in gates if blocks_release(gate)]
    optional = [
        gate for gate in gates if not gate["blocking"] and gate["status"] in UNRESOLVED_STATUSES
    ]
    print(
        f"Beta readiness register valid for v{data['release']}: "
        f"{len(unresolved)} blocking, {len(optional)} optional experimental/pending"
    )
    for gate in unresolved:
        print(f"- {gate['id']}: {gate['status']} — {gate['next_action']}")
    for gate in optional:
        print(f"- Optional {gate['id']}: {gate['status']} — {gate['summary']}")
    hosted = hosted_file_blockers()
    for item in hosted:
        print(f"- BLOCKING {item}")
    return 1 if args.require_beta_ready and (unresolved or hosted) else 0


if __name__ == "__main__":
    raise SystemExit(main())

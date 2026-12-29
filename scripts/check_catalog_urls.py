#!/usr/bin/env python3
"""Verify every model and editing catalog download URL offline and (for releases) live.

Offline mode (default) checks that `model-catalog.json` and `edit-catalog.json` stay in
sync with `src/localsr/core/edit_catalog.json`, every downloadable entry has positive
`size_bytes` and a 64-hex `sha256`, and every URL uses HTTPS on an immutable revision
(a 40-hex git commit SHA on `huggingface.co/.../resolve/<sha>/...` or a concrete release
tag on `github.com/.../releases/download/<tag>/...`).

Online mode (`--online`) additionally sends concurrent `HEAD` requests (falling back to a
1-byte `Range` `GET` on HTTP 405) to every unique URL and verifies an HTTP 200/206
response whose `Content-Length` (or `Content-Range` total) equals `size_bytes`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
CONTENT_RANGE_TOTAL_RE = re.compile(r"^bytes\s+\d+-\d+/(\d+)$", re.IGNORECASE)
UNSET_REVISION = "revision-not-set"

MODEL_CATALOG_BUNDLE_SECTIONS = (
    "video_models",
    "interpolation_models",
    "audio_models",
    "photo_models",
)
MODEL_CATALOG_FLAT_SECTIONS = (
    "models",
    "step_downloads",
)


class CatalogUrlError(ValueError):
    """Raised when a catalog entry fails offline validation or live HTTP verification."""


@dataclasses.dataclass(frozen=True)
class CatalogDownloadEntry:
    source: str
    model_id: str
    filename: str
    download_url: str
    size_bytes: int
    sha256: str


def collect_catalog_entries(root: Path = ROOT) -> list[CatalogDownloadEntry]:
    model_catalog_path = root / "desktop" / "src-tauri" / "resources" / "model-catalog.json"
    edit_catalog_path = root / "desktop" / "src-tauri" / "resources" / "edit-catalog.json"
    src_edit_catalog_path = root / "src" / "localsr" / "core" / "edit_catalog.json"

    if not model_catalog_path.is_file():
        raise CatalogUrlError(f"Missing desktop model catalog: {model_catalog_path}")
    if not edit_catalog_path.is_file():
        raise CatalogUrlError(f"Missing desktop edit catalog: {edit_catalog_path}")
    if src_edit_catalog_path.is_file():
        if json.loads(edit_catalog_path.read_text(encoding="utf-8")) != json.loads(
            src_edit_catalog_path.read_text(encoding="utf-8")
        ):
            raise CatalogUrlError(
                "desktop/src-tauri/resources/edit-catalog.json is out of sync with "
                "src/localsr/core/edit_catalog.json; run python scripts/export_desktop_catalog.py"
            )

    model_catalog = json.loads(model_catalog_path.read_text(encoding="utf-8"))
    edit_catalog = json.loads(edit_catalog_path.read_text(encoding="utf-8"))
    entries: list[CatalogDownloadEntry] = []

    for section in MODEL_CATALOG_FLAT_SECTIONS:
        for item in model_catalog.get(section, ()):
            if item.get("availability") == "coming_soon":
                continue
            if not item.get("automated_download_allowed", True) and not item.get("download_url"):
                continue
            entries.append(
                CatalogDownloadEntry(
                    source=f"model-catalog.json:{section}",
                    model_id=str(item.get("model_id", "")),
                    filename=str(item.get("filename", "")),
                    download_url=str(item.get("download_url", "")),
                    size_bytes=int(item.get("size_bytes", 0) or 0),
                    sha256=str(item.get("sha256", "")),
                )
            )

    for section in MODEL_CATALOG_BUNDLE_SECTIONS:
        for bundle in model_catalog.get(section, ()):
            if bundle.get("availability") == "coming_soon":
                continue
            bundle_id = str(bundle.get("model_id", ""))
            for file_item in bundle.get("files", ()):
                entries.append(
                    CatalogDownloadEntry(
                        source=f"model-catalog.json:{section}",
                        model_id=bundle_id,
                        filename=str(file_item.get("filename", "")),
                        download_url=str(file_item.get("download_url", "")),
                        size_bytes=int(file_item.get("size_bytes", 0) or 0),
                        sha256=str(file_item.get("sha256", "")),
                    )
                )

    for bundle in edit_catalog.get("models", ()):
        if bundle.get("availability") == "coming_soon":
            continue
        bundle_id = str(bundle.get("model_id", ""))
        for file_item in bundle.get("files", ()):
            entries.append(
                CatalogDownloadEntry(
                    source="edit-catalog.json:models",
                    model_id=bundle_id,
                    filename=str(file_item.get("filename", "")),
                    download_url=str(file_item.get("download_url", "")),
                    size_bytes=int(file_item.get("size_bytes", 0) or 0),
                    sha256=str(file_item.get("sha256", "")),
                )
            )

    if not entries:
        raise CatalogUrlError("No downloadable catalog entries found")
    return entries


def validate_entry(entry: CatalogDownloadEntry) -> None:
    label = f"{entry.source}[{entry.model_id}:{entry.filename}]"
    if not entry.model_id or not entry.filename:
        raise CatalogUrlError(f"{label}: missing model_id or filename")
    if entry.size_bytes <= 0:
        raise CatalogUrlError(f"{label}: size_bytes must be > 0, got {entry.size_bytes}")
    if not HEX64_RE.fullmatch(entry.sha256):
        raise CatalogUrlError(
            f"{label}: sha256 must be 64 lowercase hex chars, got {entry.sha256!r}"
        )

    url = entry.download_url
    if not url or any(ch.isspace() for ch in url) or "{" in url or "}" in url:
        raise CatalogUrlError(f"{label}: malformed download_url {url!r}")
    if UNSET_REVISION in url:
        raise CatalogUrlError(f"{label}: download_url still contains {UNSET_REVISION!r}: {url}")

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise CatalogUrlError(f"{label}: download_url must use https://, got {url!r}")

    parts = [part for part in parsed.path.split("/") if part]
    if parsed.netloc == "huggingface.co":
        # Expected: /<owner>/<repo>/resolve/<40-hex-sha>/<path...>
        # or /datasets/<owner>/<repo>/resolve/<40-hex-sha>/<path...>
        if parts and parts[0] in {"datasets", "spaces"}:
            resolve_idx = 3
        else:
            resolve_idx = 2
        if len(parts) <= resolve_idx + 2 or parts[resolve_idx] != "resolve":
            raise CatalogUrlError(
                f"{label}: Hugging Face URL must use /<owner>/<repo>/resolve/<40-hex-sha>/<file>: {url}"
            )
        revision = parts[resolve_idx + 1]
        if not HEX40_RE.fullmatch(revision):
            raise CatalogUrlError(
                f"{label}: Hugging Face URL must pin a 40-char lowercase commit SHA, got {revision!r} in {url}"
            )
    elif parsed.netloc == "github.com":
        # Expected: /<owner>/<repo>/releases/download/<tag>/<asset>
        # or /<owner>/<repo>/raw/<40-hex-sha>/<path...>
        if len(parts) == 6 and parts[2] == "releases" and parts[3] == "download":
            tag = parts[4]
            if not tag or tag.lower() == "latest":
                raise CatalogUrlError(
                    f"{label}: GitHub release URL must pin an explicit tag, got {tag!r} in {url}"
                )
        elif len(parts) >= 5 and parts[2] == "raw":
            revision = parts[3]
            if not HEX40_RE.fullmatch(revision):
                raise CatalogUrlError(
                    f"{label}: GitHub raw URL must pin a 40-char lowercase commit SHA, got {revision!r} in {url}"
                )
        else:
            raise CatalogUrlError(
                f"{label}: GitHub URL must use /<owner>/<repo>/releases/download/<tag>/<asset> "
                f"or /<owner>/<repo>/raw/<40-hex-sha>/<file>: {url}"
            )
    elif parsed.netloc in {
        "qaihub-public-assets.s3.us-west-2.amazonaws.com",
        "storage.googleapis.com",
    }:
        if len(parts) < 2:
            raise CatalogUrlError(f"{label}: incomplete asset path in {url}")
    else:
        raise CatalogUrlError(f"{label}: unsupported download host {parsed.netloc!r} in {url}")


def validate_catalog_entries(root: Path = ROOT) -> list[CatalogDownloadEntry]:
    entries = collect_catalog_entries(root)
    errors: list[str] = []
    by_url_size: dict[str, tuple[int, str]] = {}
    for entry in entries:
        try:
            validate_entry(entry)
        except CatalogUrlError as exc:
            errors.append(str(exc))
            continue
        prior = by_url_size.get(entry.download_url)
        if prior is not None and (prior[0] != entry.size_bytes or prior[1] != entry.sha256):
            errors.append(
                f"{entry.source}[{entry.model_id}:{entry.filename}]: conflicting size_bytes/sha256 "
                f"for shared URL {entry.download_url}"
            )
        else:
            by_url_size[entry.download_url] = (entry.size_bytes, entry.sha256)
    if errors:
        raise CatalogUrlError("\n".join(errors))
    return entries


def _extract_remote_size(status: int, headers) -> int | None:
    if status == 206:
        content_range = headers.get("Content-Range", "")
        match = CONTENT_RANGE_TOTAL_RE.match(content_range.strip())
        if match:
            return int(match.group(1))
        return None
    if status == 200:
        content_length = headers.get("Content-Length")
        if (
            content_length is not None
            and content_length.strip().isascii()
            and content_length.strip().isdigit()
        ):
            return int(content_length.strip())
    return None


def probe_url(
    url: str,
    expected_size: int,
    *,
    label: str = "",
    timeout: float = 20.0,
    retries: int = 3,
    backoff_seconds: float = 1.0,
    opener=urllib.request.urlopen,
) -> None:
    prefix = f"{label} ({url})" if label else url
    attempt = 0
    method = "HEAD"
    while True:
        attempt += 1
        headers = {"User-Agent": "LocalSR-CatalogCheck/1.0"}
        if method == "GET":
            headers["Range"] = "bytes=0-0"
        request = urllib.request.Request(url, method=method, headers=headers)
        try:
            with opener(request, timeout=timeout) as response:
                status = getattr(response, "status", 200)
                if status not in (200, 206):
                    raise CatalogUrlError(f"{prefix}: expected HTTP 200/206, got HTTP {status}")
                remote_size = _extract_remote_size(status, response.headers)
                if remote_size is None:
                    if method == "HEAD":
                        method = "GET"
                        attempt -= 1
                        continue
                    raise CatalogUrlError(
                        f"{prefix}: server did not report a verifiable file size (HTTP {status})"
                    )
                if remote_size != expected_size:
                    raise CatalogUrlError(
                        f"{prefix}: remote size {remote_size} != catalog size_bytes {expected_size}"
                    )
                return
        except urllib.error.HTTPError as exc:
            code = exc.code
            err_code = exc.headers.get("X-Error-Code", "") if exc.headers else ""
            detail = f" ({err_code})" if err_code else ""
            if code in {405, 501} and method == "HEAD":
                method = "GET"
                attempt -= 1
                continue
            transient = code in {408, 425, 429} or 500 <= code < 600
            if transient and attempt < retries:
                time.sleep(backoff_seconds * attempt)
                continue
            raise CatalogUrlError(
                f"{prefix}: server returned HTTP {code} {exc.reason}{detail}"
            ) from exc
        except CatalogUrlError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            if attempt < retries:
                time.sleep(backoff_seconds * attempt)
                continue
            raise CatalogUrlError(
                f"{prefix}: network error after {attempt} attempts: {exc}"
            ) from exc


def verify_urls_online(
    entries: list[CatalogDownloadEntry],
    *,
    workers: int = 12,
    timeout: float = 20.0,
    retries: int = 3,
) -> int:
    unique: dict[str, CatalogDownloadEntry] = {}
    for entry in entries:
        unique.setdefault(entry.download_url, entry)

    failures: list[str] = []

    def _check_one(item: CatalogDownloadEntry) -> None:
        probe_url(
            item.download_url,
            item.size_bytes,
            label=f"{item.source}[{item.model_id}:{item.filename}]",
            timeout=timeout,
            retries=retries,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        future_map = {pool.submit(_check_one, item): item for item in unique.values()}
        for future in concurrent.futures.as_completed(future_map):
            try:
                future.result()
            except CatalogUrlError as exc:
                failures.append(str(exc))

    if failures:
        failures.sort()
        raise CatalogUrlError(
            f"{len(failures)} of {len(unique)} catalog download URL(s) failed live check:\n"
            + "\n".join(f"  - {msg}" for msg in failures)
        )
    return len(unique)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--online",
        action="store_true",
        help="Verify every unique catalog URL returns HTTP 200 and matching Content-Length",
    )
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--retries", type=int, default=3)
    args = parser.parse_args(argv)

    try:
        entries = validate_catalog_entries(args.root)
        if args.online:
            checked = verify_urls_online(
                entries, workers=args.workers, timeout=args.timeout, retries=args.retries
            )
            print(
                f"Catalog URLs verified online: {len(entries)} entries ({checked} unique URLs) HTTP 200 + size match"
            )
        else:
            unique_count = len({entry.download_url for entry in entries})
            print(
                f"Catalog URLs valid offline: {len(entries)} entries ({unique_count} unique pinned URLs)"
            )
    except CatalogUrlError as exc:
        print(f"Catalog URL check failed:\n{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

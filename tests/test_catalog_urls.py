"""Offline and simulated-HTTP tests for scripts/check_catalog_urls.py."""

from __future__ import annotations

import email.message
import importlib.util
import io
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "check_catalog_urls", ROOT / "scripts" / "check_catalog_urls.py"
)
assert _SPEC is not None and _SPEC.loader is not None
catalog_urls = importlib.util.module_from_spec(_SPEC)
sys.modules["check_catalog_urls"] = catalog_urls
_SPEC.loader.exec_module(catalog_urls)


def _sample_entry(**overrides) -> catalog_urls.CatalogDownloadEntry:
    defaults = {
        "source": "model-catalog.json:models",
        "model_id": "migan",
        "filename": "migan_pipeline_v2.onnx",
        "download_url": (
            "https://huggingface.co/andraniksargsyan/migan/resolve/"
            "1538c135034b8cfe7a8472f34d09c8a5a45b17a7/migan_pipeline_v2.onnx"
        ),
        "size_bytes": 28_079_181,
        "sha256": "6f1f3530a1a2324b19752018ce756088b07973cda8d7d890034ace5c8a48c40b",
    }
    defaults.update(overrides)
    return catalog_urls.CatalogDownloadEntry(**defaults)


def test_all_shipped_model_and_edit_catalog_urls_are_valid_and_pinned():
    entries = catalog_urls.validate_catalog_entries(ROOT)
    assert len(entries) >= 140
    by_id = {
        entry.model_id: entry for entry in entries if entry.source == "model-catalog.json:models"
    }
    assert "migan" in by_id
    assert (
        by_id["migan"].download_url == "https://huggingface.co/andraniksargsyan/migan/resolve/"
        "1538c135034b8cfe7a8472f34d09c8a5a45b17a7/migan_pipeline_v2.onnx"
    )


@pytest.mark.parametrize(
    ("override", "match"),
    [
        (
            {
                "download_url": (
                    "https://huggingface.co/andraniksargsyan/migan/resolve/main/migan_pipeline_v2.onnx"
                )
            },
            "40-char lowercase commit SHA",
        ),
        (
            {
                "download_url": (
                    "https://huggingface.co/andraniksargsyan/migan/resolve/1538c13/migan_pipeline_v2.onnx"
                )
            },
            "40-char lowercase commit SHA",
        ),
        (
            {
                "download_url": (
                    "http://huggingface.co/andraniksargsyan/migan/resolve/"
                    "1538c135034b8cfe7a8472f34d09c8a5a45b17a7/migan_pipeline_v2.onnx"
                )
            },
            "https://",
        ),
        (
            {
                "download_url": (
                    "https://github.com/HerRei/localsr-models/releases/download/latest/foo.safetensors"
                )
            },
            "explicit tag",
        ),
        (
            {
                "download_url": (
                    "https://github.com/Rikorose/DeepFilterNet/raw/main/models/DeepFilterNet3_onnx.tar.gz"
                )
            },
            "40-char lowercase commit SHA",
        ),
        ({"size_bytes": 0}, "size_bytes must be > 0"),
        ({"sha256": "abc"}, "64 lowercase hex"),
    ],
)
def test_validate_entry_rejects_unpinned_or_malformed_metadata(override, match):
    entry = _sample_entry(**override)
    with pytest.raises(catalog_urls.CatalogUrlError, match=match):
        catalog_urls.validate_entry(entry)


class _FakeResponse:
    def __init__(self, status: int, headers: dict[str, str]):
        self.status = status
        msg = email.message.Message()
        for key, value in headers.items():
            msg[key] = value
        self.headers = msg

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _http_error(url: str, code: int, reason: str, headers: dict[str, str] | None = None):
    msg = email.message.Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError(url, code, reason, msg, io.BytesIO(b""))


def test_probe_url_flags_404_entry_not_found_immediately_without_retrying():
    calls = []

    def opener(request, timeout=20.0):
        calls.append((request.get_method(), timeout))
        raise _http_error(request.full_url, 404, "Not Found", {"X-Error-Code": "EntryNotFound"})

    with pytest.raises(catalog_urls.CatalogUrlError, match=r"HTTP 404 Not Found \(EntryNotFound\)"):
        catalog_urls.probe_url(
            "https://huggingface.co/andraniksargsyan/migan/resolve/"
            "406830d0fa60666da0071c342ad2fbc8f30c5c64/migan_pipeline_v2.onnx",
            28_079_181,
            label="migan",
            retries=3,
            backoff_seconds=0.0,
            opener=opener,
        )
    assert len(calls) == 1


def test_probe_url_flags_remote_size_mismatch():
    def opener(_request, timeout=20.0):
        return _FakeResponse(200, {"Content-Length": "12345"})

    with pytest.raises(
        catalog_urls.CatalogUrlError, match="remote size 12345 != catalog size_bytes 28079181"
    ):
        catalog_urls.probe_url(
            "https://huggingface.co/andraniksargsyan/migan/resolve/"
            "1538c135034b8cfe7a8472f34d09c8a5a45b17a7/migan_pipeline_v2.onnx",
            28_079_181,
            opener=opener,
        )


def test_probe_url_retries_transient_503_and_supports_405_range_fallback():
    methods: list[tuple[str, str | None]] = []

    def opener(request, timeout=20.0):
        method = request.get_method()
        range_hdr = request.headers.get("Range")
        methods.append((method, range_hdr))
        if len(methods) == 1:
            raise _http_error(request.full_url, 503, "Service Unavailable")
        if len(methods) == 2:
            raise _http_error(request.full_url, 405, "Method Not Allowed")
        return _FakeResponse(206, {"Content-Range": "bytes 0-0/28079181"})

    catalog_urls.probe_url(
        "https://huggingface.co/andraniksargsyan/migan/resolve/"
        "1538c135034b8cfe7a8472f34d09c8a5a45b17a7/migan_pipeline_v2.onnx",
        28_079_181,
        retries=3,
        backoff_seconds=0.0,
        opener=opener,
    )
    assert methods == [("HEAD", None), ("HEAD", None), ("GET", "bytes=0-0")]


def test_probe_url_falls_back_to_range_when_head_omits_size_and_rejects_unverifiable_sizes():
    methods: list[tuple[str, str | None]] = []

    def range_fallback_opener(request, timeout=20.0):
        method = request.get_method()
        range_hdr = request.headers.get("Range")
        methods.append((method, range_hdr))
        if method == "HEAD":
            return _FakeResponse(200, {})
        return _FakeResponse(206, {"Content-Range": "bytes 0-0/28079181", "Content-Length": "1"})

    url = (
        "https://huggingface.co/andraniksargsyan/migan/resolve/"
        "1538c135034b8cfe7a8472f34d09c8a5a45b17a7/migan_pipeline_v2.onnx"
    )
    catalog_urls.probe_url(url, 28_079_181, opener=range_fallback_opener)
    assert methods == [("HEAD", None), ("GET", "bytes=0-0")]

    for bad_get_response in (
        _FakeResponse(200, {}),
        _FakeResponse(200, {"Content-Length": "invalid"}),
        _FakeResponse(206, {"Content-Length": "1"}),
        _FakeResponse(206, {"Content-Range": "bytes 0-0/*", "Content-Length": "1"}),
    ):
        with pytest.raises(catalog_urls.CatalogUrlError, match="verifiable file size"):
            catalog_urls.probe_url(
                url,
                1,
                opener=lambda req, timeout=20.0, resp=bad_get_response: (
                    _FakeResponse(200, {}) if req.get_method() == "HEAD" else resp
                ),
            )

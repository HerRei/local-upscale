#!/usr/bin/env python3
"""Generate compact, synthetic 0.6.x and 0.7.x user-data upgrade fixtures (T7).

Each SQLite database matches the exact table/column DDL of its historical release
tag (verified from git tags v0.6.4-beta and v0.7.4-beta) and uses synthetic paths
only so no personal paths or user media enter the repository.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

FIXTURE_ROOT = Path(__file__).resolve().parent


def _open_clean_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    # Keep checked-in fixtures as a single self-contained rollback-journal file.
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def build_v064_fixture(dest: Path) -> None:
    """Create a v0.6.4-beta style queue.db + schema_version 1 settings.json."""
    dest.mkdir(parents=True, exist_ok=True)
    conn = _open_clean_db(dest / "queue.db")
    try:
        # Exact v0.6.4-beta DDL: media (16 cols), jobs (14 cols), no step_paint,
        # no patch_timings, no media_settings, no saved_model_runs, no host_speeds.
        conn.executescript(
            """
            CREATE TABLE media (
                id TEXT PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                frame_count INTEGER NOT NULL DEFAULT 0,
                fps REAL NOT NULL DEFAULT 0,
                duration_seconds REAL NOT NULL DEFAULT 0,
                preview_data_url TEXT NOT NULL DEFAULT '',
                probe_status TEXT NOT NULL DEFAULT 'pending',
                error TEXT NOT NULL DEFAULT '',
                selected INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                hdr_format TEXT NOT NULL DEFAULT '',
                audio_warning TEXT NOT NULL DEFAULT '',
                has_audio INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX media_created_idx ON media(created_at);

            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                request_json TEXT NOT NULL,
                progress REAL NOT NULL DEFAULT 0,
                output_path TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                elapsed_seconds REAL NOT NULL DEFAULT 0,
                ui_json TEXT NOT NULL DEFAULT '',
                hidden INTEGER NOT NULL DEFAULT 0,
                scratch_path TEXT NOT NULL DEFAULT '',
                partial_json TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX jobs_queue_idx ON jobs(status, created_at);
            CREATE INDEX jobs_media_results_idx ON jobs(media_id, updated_at);
            """
        )

        conn.execute(
            """
            INSERT INTO media (
                id, path, name, kind, width, height, frame_count, fps,
                duration_seconds, preview_data_url, probe_status, error,
                selected, created_at, hdr_format, audio_warning, has_audio
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "m064-photo",
                "/synthetic/v064/portrait.png",
                "portrait.png",
                "image",
                1280,
                960,
                1,
                0.0,
                0.0,
                "",
                "ready",
                "",
                1,
                1700000001000,
                "",
                "",
                0,
            ),
        )
        conn.execute(
            """
            INSERT INTO media (
                id, path, name, kind, width, height, frame_count, fps,
                duration_seconds, preview_data_url, probe_status, error,
                selected, created_at, hdr_format, audio_warning, has_audio
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "m064-video",
                "/synthetic/v064/holiday.mp4",
                "holiday.mp4",
                "video",
                640,
                360,
                120,
                24.0,
                5.0,
                "",
                "ready",
                "",
                0,
                1700000002000,
                "HLG",
                "",
                1,
            ),
        )

        photo_req = json.dumps(
            {
                "type": "job_request",
                "data": {
                    "job_id": "j064-photo-done",
                    "image_path": "/synthetic/v064/portrait.png",
                    "model_path": "/synthetic/models/localsr_quick_x4_v1.safetensors",
                    "model_id": "localsr_quick_x4_v1",
                    "output_path": "/synthetic/v064/out/portrait_4x.png",
                    "output_format": "png",
                    "device": "cpu",
                    "precision": "fp32",
                    "tile_size": 256,
                    "halo": 16,
                    "output_scale": 4,
                    "safe_memory": True,
                },
            },
            separators=(",", ":"),
        )
        video_req = json.dumps(
            {
                "type": "video_job_request",
                "data": {
                    "job_id": "j064-video-partial",
                    "video_path": "/synthetic/v064/holiday.mp4",
                    "model_path": "/synthetic/models/localsr_quick_x4_v1.safetensors",
                    "model_id": "localsr_quick_x4_v1",
                    "output_video_path": "/synthetic/v064/out/holiday_2x.mp4",
                    "container": "mp4",
                    "video_codec": "av1",
                    "crf": 20,
                    "device": "cpu",
                    "precision": "fp32",
                    "tile_size": 256,
                    "halo": 16,
                    "output_scale": 2,
                    "safe_memory": True,
                },
            },
            separators=(",", ":"),
        )
        running_req = json.dumps(
            {
                "type": "job_request",
                "data": {
                    "job_id": "j064-stale-running",
                    "image_path": "/synthetic/v064/portrait.png",
                    "model_path": "/synthetic/models/localsr_quick_x4_v1.safetensors",
                    "output_path": "/synthetic/v064/out/portrait_interrupted.png",
                    "output_format": "png",
                    "device": "cpu",
                    "precision": "fp32",
                    "tile_size": 256,
                    "halo": 16,
                    "output_scale": 2,
                    "safe_memory": True,
                },
            },
            separators=(",", ":"),
        )

        conn.executemany(
            """
            INSERT INTO jobs (
                id, media_id, status, request_json, progress, output_path, error,
                created_at, updated_at, elapsed_seconds, ui_json, hidden,
                scratch_path, partial_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "j064-photo-done",
                    "m064-photo",
                    "completed",
                    photo_req,
                    100.0,
                    "/synthetic/v064/out/portrait_4x.png",
                    "",
                    1700000010000,
                    1700000022000,
                    12.5,
                    json.dumps({"quality": "quick", "content": "photo"}, separators=(",", ":")),
                    0,
                    "",
                    "",
                ),
                (
                    "j064-video-partial",
                    "m064-video",
                    "completed",
                    video_req,
                    100.0,
                    "/synthetic/v064/out/holiday_2x.mp4",
                    "",
                    1700000030000,
                    1700000055000,
                    25.0,
                    json.dumps({"quality": "quick", "content": "photo"}, separators=(",", ":")),
                    0,
                    "",
                    json.dumps({"kept_frames": 48, "kept_seconds": 2.0}, separators=(",", ":")),
                ),
                (
                    "j064-stale-running",
                    "m064-photo",
                    "running",
                    running_req,
                    40.0,
                    "",
                    "",
                    1700000060000,
                    1700000065000,
                    5.0,
                    "{}",
                    0,
                    "",
                    "",
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    # Schema version 1 settings.json (from 0.6.x): includes preprocess_model_id,
    # legacy fused enable_face_model, legacy video_codec="av1", and user recipes.
    settings_v064 = {
        "schema_version": 1,
        "ui": {
            "task": "upscale",
            "quality": "best",
            "content": "photo",
            "selected_model_id": "localsr_quick_x4_v1",
            "preprocess_model_id": "denoise_realplksr_1x",
            "fixes": ["noise", "faces"],
            "enable_face_model": True,
            "face_fidelity": 0.65,
            "output_scale": 4,
            "output_format": "png",
            "jpeg_quality": 92,
            "tile_size": 256,
            "halo": 16,
            "precision": "fp32",
            "safe_memory": True,
            "video_codec": "av1",
            "video_container": "mp4",
            "output_directory": "/synthetic/v064/exports",
            "privacy_choice_made": True,
        },
        "recipes": [
            {
                "id": "r064-portrait",
                "name": "Portrait Cleanup",
                "task": "upscale",
                "model_id": "localsr_quick_x4_v1",
                "output_scale": 4,
                "tile_size": 256,
                "halo": 16,
                "precision": "fp32",
                "safe_memory": True,
                "output_format": "png",
                "jpeg_quality": 92,
                "quality": "best",
                "content": "photo",
                "fixes": ["noise", "faces"],
                "stages": [
                    {"kind": "fix", "fix": "noise", "model_id": "denoise_realplksr_1x"},
                    {"kind": "face_restore", "model_id": "legacy_codeformer", "fidelity": 0.7},
                ],
            },
            {
                "id": "r064-clip",
                "name": "Quick Clip 2x",
                "task": "video",
                "model_id": "localsr_quick_x4_v1",
                "output_scale": 2,
                "tile_size": 256,
                "halo": 16,
                "precision": "fp32",
                "safe_memory": True,
                "video_container": "mp4",
                "video_codec": "hevc",
                "video_crf": 19,
                "quality": "quick",
                "content": "photo",
            },
        ],
    }
    (dest / "settings.json").write_text(
        json.dumps(settings_v064, indent=2) + "\n", encoding="utf-8"
    )


def build_v074_fixture(dest: Path) -> None:
    """Create a v0.7.4-beta style queue.db + schema_version 2 settings.json."""
    dest.mkdir(parents=True, exist_ok=True)
    conn = _open_clean_db(dest / "queue.db")
    try:
        # Exact v0.7.4-beta DDL: has patch_timings, step_paint (without largest_share),
        # saved_model_runs, saved_engine_speeds, output_sha256, scratch_identity_json;
        # predates 0.8.0's queue_position, chained_from, beside_folder, thumbnail_data_url,
        # source_format/bits/raw_cfa/fits_json/probe_error_code, media_settings, host_speeds.
        conn.executescript(
            """
            CREATE TABLE media (
                id TEXT PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                frame_count INTEGER NOT NULL DEFAULT 0,
                fps REAL NOT NULL DEFAULT 0,
                duration_seconds REAL NOT NULL DEFAULT 0,
                preview_data_url TEXT NOT NULL DEFAULT '',
                probe_status TEXT NOT NULL DEFAULT 'pending',
                error TEXT NOT NULL DEFAULT '',
                selected INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                hdr_format TEXT NOT NULL DEFAULT '',
                audio_warning TEXT NOT NULL DEFAULT '',
                field_order TEXT NOT NULL DEFAULT '',
                image_sequence INTEGER NOT NULL DEFAULT 0,
                sequence_fps REAL,
                repair_found INTEGER NOT NULL DEFAULT 0,
                has_audio INTEGER NOT NULL DEFAULT 1
            );
            CREATE INDEX media_created_idx ON media(created_at);

            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                request_json TEXT NOT NULL,
                progress REAL NOT NULL DEFAULT 0,
                output_path TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                elapsed_seconds REAL NOT NULL DEFAULT 0,
                ui_json TEXT NOT NULL DEFAULT '',
                hidden INTEGER NOT NULL DEFAULT 0,
                scratch_path TEXT NOT NULL DEFAULT '',
                scratch_identity_json TEXT NOT NULL DEFAULT '',
                output_sha256 TEXT NOT NULL DEFAULT '',
                partial_json TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX jobs_queue_idx ON jobs(status, created_at);
            CREATE INDEX jobs_media_results_idx ON jobs(media_id, updated_at);

            CREATE TABLE patch_timings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                model_id TEXT NOT NULL,
                device TEXT NOT NULL,
                elapsed_seconds REAL NOT NULL
            );
            CREATE INDEX patch_timings_idx ON patch_timings(model_id, device, id);

            CREATE TABLE step_paint (
                media_id TEXT NOT NULL REFERENCES media(id) ON DELETE CASCADE,
                step TEXT NOT NULL,
                strokes TEXT NOT NULL DEFAULT '',
                marks INTEGER NOT NULL DEFAULT 0,
                rev INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (media_id, step)
            );

            CREATE TABLE saved_model_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT UNIQUE,
                request_json TEXT NOT NULL,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                frame_count INTEGER NOT NULL DEFAULT 0,
                hdr_format TEXT NOT NULL DEFAULT '',
                elapsed_seconds REAL NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX saved_model_runs_idx ON saved_model_runs(created_at DESC, id DESC);

            CREATE TABLE saved_engine_speeds (
                profile_key TEXT PRIMARY KEY,
                speeds_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            """
        )

        conn.executemany(
            """
            INSERT INTO media (
                id, path, name, kind, width, height, frame_count, fps,
                duration_seconds, preview_data_url, probe_status, error,
                selected, created_at, hdr_format, audio_warning, field_order,
                image_sequence, sequence_fps, repair_found, has_audio
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "m074-photo",
                    "/synthetic/v074/scan_01.tif",
                    "scan_01.tif",
                    "image",
                    2048,
                    1536,
                    1,
                    0.0,
                    0.0,
                    "",
                    "ready",
                    "",
                    1,
                    1730000001000,
                    "",
                    "",
                    "",
                    0,
                    None,
                    3,
                    0,
                ),
                (
                    "m074-video",
                    "/synthetic/v074/reel_02.mkv",
                    "reel_02.mkv",
                    "video",
                    1280,
                    720,
                    90,
                    30.0,
                    3.0,
                    "",
                    "ready",
                    "",
                    0,
                    1730000002000,
                    "PQ",
                    "",
                    "progressive",
                    0,
                    None,
                    0,
                    1,
                ),
            ],
        )

        conn.execute(
            "INSERT INTO step_paint (media_id, step, strokes, marks, rev) VALUES (?, ?, ?, ?, ?)",
            (
                "m074-photo",
                "repair",
                json.dumps([{"mode": "paint", "radius": 12, "points": [[10, 10], [20, 20]]}]),
                2,
                4,
            ),
        )

        req_photo = json.dumps(
            {
                "type": "job_request",
                "data": {
                    "job_id": "j074-photo-done",
                    "image_path": "/synthetic/v074/scan_01.tif",
                    "model_path": "/synthetic/models/hat_s_x4.safetensors",
                    "model_id": "hat_s_x4",
                    "output_path": "/synthetic/v074/out/scan_01_4x.tif",
                    "output_format": "tif",
                    "device": "cpu",
                    "precision": "auto",
                    "tile_size": 256,
                    "halo": 32,
                    "output_scale": 4,
                    "safe_memory": True,
                },
            },
            separators=(",", ":"),
        )
        req_video = json.dumps(
            {
                "type": "video_job_request",
                "data": {
                    "job_id": "j074-video-done",
                    "video_path": "/synthetic/v074/reel_02.mkv",
                    "model_path": "/synthetic/models/localsr_quick_x4_v1.safetensors",
                    "model_id": "localsr_quick_x4_v1",
                    "output_video_path": "/synthetic/v074/out/reel_02_2x.mkv",
                    "container": "mkv",
                    "video_codec": "ffv1",
                    "crf": 18,
                    "device": "cpu",
                    "precision": "auto",
                    "tile_size": 256,
                    "halo": 16,
                    "output_scale": 2,
                    "safe_memory": True,
                },
            },
            separators=(",", ":"),
        )
        req_queued = json.dumps(
            {
                "type": "job_request",
                "data": {
                    "job_id": "j074-queued",
                    "image_path": "/synthetic/v074/scan_01.tif",
                    "model_path": "/synthetic/models/hat_s_x4.safetensors",
                    "output_path": "/synthetic/v074/out/scan_01_2x.png",
                    "output_format": "png",
                    "device": "cpu",
                    "precision": "auto",
                    "tile_size": 256,
                    "halo": 16,
                    "output_scale": 2,
                    "safe_memory": True,
                },
            },
            separators=(",", ":"),
        )

        conn.executemany(
            """
            INSERT INTO jobs (
                id, media_id, status, request_json, progress, output_path, error,
                created_at, updated_at, elapsed_seconds, ui_json, hidden,
                scratch_path, scratch_identity_json, output_sha256, partial_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "j074-photo-done",
                    "m074-photo",
                    "completed",
                    req_photo,
                    100.0,
                    "/synthetic/v074/out/scan_01_4x.tif",
                    "",
                    1730000010000,
                    1730000019000,
                    9.25,
                    json.dumps({"quality": "best", "content": "film"}, separators=(",", ":")),
                    0,
                    "",
                    "",
                    "a" * 64,
                    "",
                ),
                (
                    "j074-video-done",
                    "m074-video",
                    "completed",
                    req_video,
                    100.0,
                    "/synthetic/v074/out/reel_02_2x.mkv",
                    "",
                    1730000020000,
                    1730000050000,
                    30.0,
                    json.dumps({"quality": "quick", "content": "photo"}, separators=(",", ":")),
                    0,
                    "",
                    "",
                    "b" * 64,
                    json.dumps({"output_duration_seconds": 3.0}, separators=(",", ":")),
                ),
                (
                    "j074-queued",
                    "m074-photo",
                    "queued",
                    req_queued,
                    0.0,
                    "",
                    "",
                    1730000060000,
                    1730000060000,
                    0.0,
                    "{}",
                    0,
                    "",
                    "",
                    "",
                    "",
                ),
            ],
        )

        conn.execute(
            "INSERT INTO patch_timings (model_id, device, elapsed_seconds) VALUES (?, ?, ?)",
            ("hat_s_x4", "cpu", 0.42),
        )
        conn.execute(
            """
            INSERT INTO saved_model_runs (
                job_id, request_json, width, height, frame_count, hdr_format,
                elapsed_seconds, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("j074-photo-done", req_photo, 2048, 1536, 1, "", 9.25, 1730000019000),
        )
        conn.execute(
            "INSERT INTO saved_engine_speeds (profile_key, speeds_json, updated_at) VALUES (?, ?, ?)",
            (
                "cpu|auto|false",
                json.dumps(
                    [
                        {
                            "model_id": "hat_s_x4",
                            "unit": "megapixel",
                            "backend": "cpu",
                            "seconds": 3.5,
                            "updated": 1730000019.0,
                        }
                    ]
                ),
                1730000019000,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # Schema version 2 settings.json (from 0.7.4): exercises 0.7.x shims
    # (precision_automatic, content_domain, output_format_070), step_stages,
    # fix_stages, recipe_pins/recent, and rich recipes with target_size.
    settings_v074 = {
        "schema_version": 2,
        "ui": {
            "task": "upscale",
            "quality": "best",
            "content": "photo",
            "content_domain": "film",
            "selected_model_id": "hat_s_x4",
            "fix_stages": [{"fix": "blur", "model_id": "nafnet_gopro_deblur"}],
            "step_stages": [{"step": "grain", "params": {"strength": 35, "size": 1.5}}],
            "fixes": ["blur"],
            "output_scale": 4,
            "output_format": "tif",
            "output_format_070": "dng",
            "output_bit_depth": 16,
            "jpeg_quality": 95,
            "tile_size": 256,
            "halo": 32,
            "precision": "fp32",
            "precision_automatic": True,
            "safe_memory": True,
            "automatic_video_format": True,
            "video_codec": "auto",
            "video_container": "mp4",
            "output_directory": "/synthetic/v074/exports",
            "recipe_pins": ["r074-film-scan"],
            "recipe_recent": ["r074-archive-video", "r074-film-scan"],
            "privacy_choice_made": True,
        },
        "recipes": [
            {
                "id": "r074-film-scan",
                "name": "35mm Film Scan",
                "task": "upscale",
                "model_id": "hat_s_x4",
                "output_scale": 4,
                "target_size": {
                    "kind": "long_edge",
                    "pixels": 4096,
                    "ppi": 300,
                },
                "tile_size": 256,
                "halo": 32,
                "precision": "fp32",
                "precision_automatic": True,
                "safe_memory": True,
                "output_format": "tif",
                "output_format_070": "dng",
                "output_bit_depth": 16,
                "quality": "best",
                "content": "photo",
                "content_domain": "film",
                "fixes": ["blur"],
                "stages": [{"kind": "fix", "fix": "blur", "model_id": "nafnet_gopro_deblur"}],
                "step_stages": [{"step": "grain", "params": {"strength": 35, "size": 1.5}}],
            },
            {
                "id": "r074-archive-video",
                "name": "Archive Video Master",
                "task": "video",
                "model_id": "localsr_quick_x4_v1",
                "output_scale": 2,
                "tile_size": 256,
                "halo": 16,
                "precision": "fp32",
                "precision_automatic": True,
                "safe_memory": True,
                "video_container": "mkv",
                "video_codec": "ffv1",
                "video_hdr_mode": "preserve",
                "video_crf": 18,
                "quality": "quick",
                "content": "photo",
            },
        ],
    }
    (dest / "settings.json").write_text(
        json.dumps(settings_v074, indent=2) + "\n", encoding="utf-8"
    )


def build_all(root: Path = FIXTURE_ROOT) -> dict:
    build_v064_fixture(root / "v0.6.4")
    build_v074_fixture(root / "v0.7.4")
    manifest = {
        "schema_version": 1,
        "fixtures": [
            {
                "release": "v0.6.4",
                "dir": "v0.6.4",
                "settings_schema_version": 1,
                "expected_media_count": 2,
                "expected_job_count": 3,
                "expected_recipe_count": 2,
                "absent_db_columns": {
                    "media": [
                        "field_order",
                        "image_sequence",
                        "beside_folder",
                        "thumbnail_data_url",
                        "source_format",
                        "probe_error_code",
                    ],
                    "jobs": [
                        "queue_position",
                        "chained_from",
                        "scratch_identity_json",
                        "output_sha256",
                    ],
                },
                "absent_db_tables": [
                    "patch_timings",
                    "step_paint",
                    "media_settings",
                    "saved_model_runs",
                    "saved_engine_speeds",
                ],
            },
            {
                "release": "v0.7.4",
                "dir": "v0.7.4",
                "settings_schema_version": 2,
                "expected_media_count": 2,
                "expected_job_count": 3,
                "expected_recipe_count": 2,
                "absent_db_columns": {
                    "media": [
                        "beside_folder",
                        "thumbnail_data_url",
                        "source_format",
                        "bits",
                        "raw_cfa",
                        "fits_json",
                        "probe_error_code",
                    ],
                    "jobs": ["queue_position", "chained_from"],
                    "step_paint": ["largest_share"],
                },
                "absent_db_tables": ["media_settings"],
            },
        ],
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    build_all()
    print(f"Generated upgrade fixtures under {FIXTURE_ROOT}")

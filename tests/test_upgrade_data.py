"""Validation tests for T7 synthetic 0.6.x and 0.7.x upgrade-data fixtures."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPGRADE_DIR = ROOT / "tests" / "upgrade_data"
MANIFEST_PATH = UPGRADE_DIR / "manifest.json"
MAX_DB_BYTES = 131_072  # 128 KiB ceiling keeps checked-in fixtures compact.
FORBIDDEN_PATH_TOKENS = ("/Users/", "/home/", "C:\\Users\\", "Application Support")


def _load_generator():
    path = UPGRADE_DIR / "generate_fixtures.py"
    spec = importlib.util.spec_from_file_location("localsr_upgrade_fixtures", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_upgrade_manifest_and_fixtures_are_valid_compact_and_synthetic():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    fixtures = manifest["fixtures"]
    releases = {entry["release"] for entry in fixtures}
    assert {"v0.6.4", "v0.7.4"}.issubset(releases)

    for entry in fixtures:
        fixture_dir = UPGRADE_DIR / entry["dir"]
        db_path = fixture_dir / "queue.db"
        settings_path = fixture_dir / "settings.json"
        assert db_path.is_file(), f"missing {db_path}"
        assert settings_path.is_file(), f"missing {settings_path}"
        assert db_path.stat().st_size <= MAX_DB_BYTES
        # No stray SQLite WAL/SHM sidecar files checked into git.
        assert not (fixture_dir / "queue.db-wal").exists()
        assert not (fixture_dir / "queue.db-shm").exists()

        # Verify SQLite integrity, synthetic paths, row counts, and exact pre-migration schema.
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
            assert verdict == "ok"
            tables = _table_names(conn)
            for absent_table in entry["absent_db_tables"]:
                assert absent_table not in tables, (
                    f"{entry['release']} fixture should predate table {absent_table}"
                )
            for table, absent_cols in entry["absent_db_columns"].items():
                cols = _table_columns(conn, table)
                for col in absent_cols:
                    assert col not in cols, (
                        f"{entry['release']} fixture should predate {table}.{col}"
                    )

            media_rows = conn.execute("SELECT id, path FROM media").fetchall()
            job_rows = conn.execute("SELECT id, output_path, request_json FROM jobs").fetchall()
            assert len(media_rows) == entry["expected_media_count"]
            assert len(job_rows) == entry["expected_job_count"]
            for _id, media_path in media_rows:
                assert media_path.startswith("/synthetic/")
                assert not any(tok in media_path for tok in FORBIDDEN_PATH_TOKENS)
            for _id, output_path, req_json in job_rows:
                assert not any(tok in output_path for tok in FORBIDDEN_PATH_TOKENS)
                assert not any(tok in req_json for tok in FORBIDDEN_PATH_TOKENS)
        finally:
            conn.close()

        # Verify settings.json structure, version, recipes, and synthetic paths.
        raw_settings = settings_path.read_text(encoding="utf-8")
        assert not any(tok in raw_settings for tok in FORBIDDEN_PATH_TOKENS)
        settings = json.loads(raw_settings)
        assert settings["schema_version"] == entry["settings_schema_version"]
        assert len(settings["recipes"]) == entry["expected_recipe_count"]


def test_upgrade_fixture_generator_matches_checked_in_content(tmp_path):
    gen = _load_generator()
    generated_manifest = gen.build_all(tmp_path)
    checked_in_manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert generated_manifest == checked_in_manifest

    for entry in checked_in_manifest["fixtures"]:
        rel = entry["dir"]
        assert (tmp_path / rel / "settings.json").read_text(encoding="utf-8") == (
            UPGRADE_DIR / rel / "settings.json"
        ).read_text(encoding="utf-8")

        with (
            sqlite3.connect(str(tmp_path / rel / "queue.db")) as gen_conn,
            sqlite3.connect(f"file:{UPGRADE_DIR / rel / 'queue.db'}?mode=ro", uri=True) as ref_conn,
        ):
            assert _table_names(gen_conn) == _table_names(ref_conn)
            for table in sorted(_table_names(ref_conn)):
                if table == "sqlite_sequence":
                    continue
                assert _table_columns(gen_conn, table) == _table_columns(ref_conn, table)
                gen_rows = gen_conn.execute(f"SELECT * FROM {table}").fetchall()
                ref_rows = ref_conn.execute(f"SELECT * FROM {table}").fetchall()
                assert gen_rows == ref_rows

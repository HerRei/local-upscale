#!/usr/bin/env bash
# Build, sign, notarize and package a LocalSR macOS arm64 (MPS) beta, including the
# separate signed engine payload the in-app updater needs when the engine identity
# changes, the portable zip, and a ready update-feed entry. Usage: scripts/release_macos_beta.sh
# The version comes from pyproject.toml; the tree must be committed. LOCALSR_FEED_NOTES
# sets the text the update dialog shows for this entry.
set -euo pipefail
if [[ -z "${LOCALSR_LEADERBOARD_URL:-}" && "${LOCALSR_NO_LEADERBOARD:-}" != "1" ]]; then
  echo "Set LOCALSR_LEADERBOARD_URL or explicitly opt out with LOCALSR_NO_LEADERBOARD=1." >&2
  exit 1
fi
cd "$(dirname "$0")/.."
# Keep the compiler, linker and SDK from the same selected toolchain. An older
# Command Line Tools linker cannot read a newer macOS SDK's library stubs.
export DEVELOPER_DIR="${DEVELOPER_DIR:-$(xcode-select -p)}"
export PATH="$HOME/.cargo/bin:$(brew --prefix rustup)/bin:$PWD/.venv/bin:$PATH"
VERSION=$(python3 -c 'import tomllib;print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
SHORT_VERSION=${VERSION%%-*}
TEAM_ID="Z2TU844D84"
IDENTITY="Developer ID Application: Hermes Reisner ($TEAM_ID)"
PROFILE=LocalSR-Z2TU844D84-notary
OUT="$PWD/build/release-$VERSION"
TARGET_DIR="${CARGO_TARGET_DIR:-desktop/src-tauri/target}"
TARGET_DIR="${TARGET_DIR%/}"
UPGRADE_CARGO_TARGET="$PWD/build/upgrade-check-target"
UPGRADE_PROBE_CACHE="$PWD/build/upgrade-probe-cache"
mkdir -p "$OUT"
OWNED_RELEASE_LOCK=0
exec 9>"$OUT/.release.lock"
python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' || {
  echo "ERROR: another macOS arm64 release build is already running in $OUT" >&2
  exit 1
}
OWNED_RELEASE_LOCK=1
export LOCALSR_RELEASE_LOCK_OUT="$OUT"
cleanup() {
  if [[ "${OWNED_RELEASE_LOCK:-1}" == "1" ]]; then
    if [[ -d "$UPGRADE_CARGO_TARGET" ]]; then
      exec 8>"$UPGRADE_CARGO_TARGET/.cargo-target.lock"
      if python3 -c 'import fcntl, sys
try:
    fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)'; then
        rm -rf "$OUT/upgrade-check" "$UPGRADE_CARGO_TARGET/debug"
        python3 -c 'import fcntl; fcntl.flock(8, fcntl.LOCK_UN)'
      else
        rm -rf "$OUT/upgrade-check"
      fi
      exec 8>&-
    else
      rm -rf "$OUT/upgrade-check"
    fi
    if [[ "${OWNED_RELEASE_LOCK:-0}" == "1" ]]; then
      python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_UN)'
      exec 9>&-
    fi
  fi
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup EXIT

thin_snapshots() {
  if command -v tmutil >/dev/null 2>&1; then
    local mount_point
    mount_point=$(df -P "$PWD" | awk 'NR==2 {print $NF}')
    tmutil thinlocalsnapshots "${mount_point:-/}" 21474836480 4 >/dev/null 2>&1 \
      || tmutil thinlocalsnapshots / 21474836480 4 >/dev/null 2>&1 \
      || true
  fi
}

free_gb() {
  python3 -c 'import shutil, sys; print(shutil.disk_usage(sys.argv[1]).free // (1024 ** 3))' "$1"
}

require_free_gb() {
  local min_gb="$1" phase="$2"
  local avail_gb
  avail_gb=$(free_gb "$PWD")
  if (( avail_gb < min_gb )); then
    echo "not enough free disk space before $phase: ${avail_gb} GiB free, need at least ${min_gb} GiB" >&2
    exit 1
  fi
}

APP_NAME="LocalSR.app"
# Public downloads come from GitHub Releases.
HOST_BASE="https://github.com/HerRei/local-upscale/releases/download/v$VERSION"
step() { printf '\n==> %s (%s)\n' "$1" "$(date +%H:%M:%S)"; }

# The source bundle archives $COMMIT, so everything the app is built from or ships must be committed.
test -z "$(git status --porcelain -- src desktop packaging scripts protocol pyproject.toml uv.lock LICENSE LICENSE-EXCEPTIONS THIRD_PARTY_NOTICES.md)" || { echo "uncommitted source changes"; exit 1; }
python scripts/check_release_version.py
python scripts/check_beta_readiness.py --require-beta-ready
python scripts/check_desktop_architecture.py
python scripts/export_desktop_catalog.py --check
python scripts/check_catalog_urls.py --online
python scripts/export_desktop_steps.py --check
# Every package of the venv must be the locked release: uv.lock for the release extras
# (docs/releasing.md installs the venv with these), resolved for this Mac by the markers.
# Same names, same versions, nothing missing and nothing extra; localsr is this checkout.
LOCK_FILE="$OUT/macos-arm64-lock.txt"
uv export --frozen --no-hashes --no-emit-project --no-header --no-annotate --extra video --extra face --extra package --extra macos-release --output-file "$LOCK_FILE" >/dev/null
python scripts/check_locked_environment.py --lock "$LOCK_FILE" --allow localsr
thin_snapshots
if [[ "${LOCALSR_PLATFORM_SIGNING:-0}" == "1" ]]; then
  require_free_gb 48 "macOS release and platform signing"
else
  require_free_gb "${LOCALSR_MIN_FREE_GB:-45}" "macOS release and update checks"
  if (( $(free_gb "$PWD") < 48 )); then
    echo "note: less than 48 GiB free; platform signing needs ~48 GiB without lean fetch" >&2
  fi
fi
# The source bundle is the last step but its inputs are built much earlier, so check
# them now rather than after half an hour of building, signing and notarizing.
for required in build/lgpl-media/dist/corresponding-source build/lgpl-media/opencv/corresponding-source \
  build/extra-sources/rawpy-0.28.0.tar.gz build/extra-sources/gcc-11.3.0-2.tar.gz; do
  test -e "$required" || {
    echo "missing corresponding-source input: $required"
    echo "Build the media runtime here (packaging/ffmpeg/install_media_runtime.py) or copy"
    echo "build/lgpl-media and build/extra-sources from a worktree that has them."
    exit 1
  }
done
python scripts/fetch_extra_sources.py --platform macos-arm64 --verify-only \
  --extra-source libraw=build/extra-sources/rawpy-0.28.0.tar.gz \
  --extra-source gcc-runtime=build/extra-sources/gcc-11.3.0-2.tar.gz >/dev/null
python -c 'import dmgbuild' 2>/dev/null || { echo "missing dmgbuild: uv pip install --python .venv/bin/python 'dmgbuild>=1.6.7,<2'"; exit 1; }
# Suggestions plan from a measured table; the unmeasured pilot never ships.
python scripts/export_autopilot.py --release-check
COMMIT=$(git rev-parse HEAD)
export LOCALSR_UPDATE_PUBLIC_KEY="$(tr -d '\n' < packaging/updates/production.pub)"
export LOCALSR_UPDATE_BACKEND=mps
export LOCALSR_UPDATE_KIND=native
export LOCALSR_ENGINE_ID="$(python scripts/release_targets.py --update-env macos-arm64-mps --commit "$COMMIT" | sed -n 's/^LOCALSR_ENGINE_ID=//p')"
echo "commit $COMMIT engine $LOCALSR_ENGINE_ID"

step "verify licensing-clean media runtime"
python scripts/verify_codec_allowlist.py --python-env "$(command -v python)" > "$OUT/runtime-policy.json"
python scripts/verify_opencv_api.py --python-env "$(command -v python)" > "$OUT/opencv-api.json"
# Wheels for a newer macOS than the app's minimum (the installer picks the newest one for
# the release Mac) would ship native files older Macs cannot load (#183, MLX in 0.6.0).
python scripts/verify_macos_deployment.py --minimum 14.0 \
  --tree "$(python -c 'import sysconfig; print(sysconfig.get_paths()["platlib"])')" > "$OUT/venv-deployment.json"
# Record the exact environment; the release PR carries its diff against the last release.
uv pip freeze --python "$(command -v python)" > "$OUT/mac-environment.txt"
# The recorded environment ships in the source bundle: it must be the lock too.
python scripts/check_locked_environment.py --lock "$LOCK_FILE" --freeze "$OUT/mac-environment.txt" --allow localsr

step "build worker and app"
python scripts/build_tauri_preview.py --skip-checks --bundles app > "$OUT/build.log" 2>&1
APP="$OUT/$APP_NAME"
rm -rf "$APP" && ditto "$TARGET_DIR/release/bundle/macos/$APP_NAME" "$APP"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $SHORT_VERSION" -c "Set :CFBundleVersion $SHORT_VERSION" "$APP/Contents/Info.plist"
python scripts/verify_codec_allowlist.py --tree "$APP" --output "$OUT/app-policy.json"
# New native files since the previous release that match a review_on_new entry need a review.
python scripts/previous_release_files.py --target macos-arm64-mps --output "$OUT/previous-engine-files.json"
python scripts/verify_shipped_binaries.py "$APP" --platform macos --check-notices --previous-files "$OUT/previous-engine-files.json" --output "$OUT/shipped-binaries.json"
python scripts/verify_macos_deployment.py --tree "$APP" > "$OUT/app-deployment.json"

step "Developer ID signing"
python scripts/sign_macos_keychain.py "$APP" --identity "$IDENTITY" --report "$OUT/signing-report.json"
python packaging/smoke_worker.py "$APP/Contents/Resources/engine/localsr-worker"
rm -f "$OUT/host-smoke.json"
HOST_SMOKE_HOME=$(mktemp -d "${TMPDIR:-/tmp}/localsr-host-smoke-home.XXXXXX")
(
  trap 'rm -rf "$HOST_SMOKE_HOME"' EXIT
  HOME="$HOST_SMOKE_HOME" LOCALSR_SMOKE_REPORT="$OUT/host-smoke.json" \
    "$APP/Contents/MacOS/localsr-next" --headless-smoke-test
)
python scripts/smoke_tauri_installer.py --verify-report "$OUT/host-smoke.json" \
  --app "$APP" --expected-version "$VERSION" \
  --update-target macos-arm64-mps --commit "$COMMIT"

notarize() {
  local file="$1" report="$2"
  xcrun notarytool submit "$file" --keychain-profile "$PROFILE" --wait --output-format json > "$report"
  python3 -c "import json,sys; r=json.load(open(sys.argv[1])); print(r.get('status'), r.get('id')); sys.exit(0 if r.get('status')=='Accepted' else 1)" "$report"
}

step "notarize app"
rm -f "$OUT/notarize-app.zip" && ditto -c -k --keepParent "$APP" "$OUT/notarize-app.zip"
notarize "$OUT/notarize-app.zip" "$OUT/notary-app.json"
rm -f "$OUT/notarize-app.zip"
xcrun stapler staple "$APP" && xcrun stapler validate "$APP"
spctl --assess --type execute --verbose=2 "$APP"

step "portable zip"
# LocalSR.app as stapled above, with the marker that keeps the copy's data in LocalSR-Data
# beside it (#200). The ticket is stapled to the app inside; the zip itself is notarized
# too, as Apple then checks the exact copy users download. The smoke test runs the unzipped
# copy and fails if anything in ~/Library/Application Support/LocalSR or ~/Library/Caches/
# LocalSR changes, so quit any running LocalSR first. A translocated start (the zip opened
# from Downloads) needs the published zip: docs/releasing.md has that check by hand.
PORTABLE="$OUT/LocalSR-v$VERSION-macOS-arm64-portable.zip"
python scripts/make_portable_zip.py build --target macos-arm64-mps --app "$APP" --out "$OUT"
notarize "$PORTABLE" "$OUT/notary-portable.json"
python scripts/make_portable_zip.py smoke "$PORTABLE" --report "$OUT/portable-smoke.json"

step "disk image"
DMG="$OUT/LocalSR-v$VERSION-macOS-arm64.dmg"
# The drag-to-Applications window: app, Applications shortcut and the arrow background.
python scripts/make_macos_dmg.py --app "$APP" --out "$DMG" --volname "LocalSR $VERSION" > "$OUT/dmg-build.log" 2>&1
codesign --force --sign "$IDENTITY" --timestamp "$DMG"
notarize "$DMG" "$OUT/notary-dmg.json"
xcrun stapler staple "$DMG" && xcrun stapler validate "$DMG"
spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG"
python scripts/verify_tauri_release_package.py "$DMG" --platform macos --architecture arm64 \
  --report "$OUT/dmg-architecture.json"

step "signed update archive"
UPDATE="$OUT/LocalSR-v$VERSION-macOS-arm64.app.tar.gz"
rm -f "$UPDATE" "$UPDATE.sig"
# macOS tar stores extended attributes as hidden AppleDouble "._" entries by default.
# The updater strips the bundle name from every entry, so the top-level "._<app>" entry
# became an empty path and unpacking failed (0.1.0/0.1.1). Write plain entries only. For the
# same reason bsdtar must not read sparse files as sparse: it would write such a file under a
# made-up name ("GNUSparseFile.0/..."), which the app's engine reader (and Tauri's installer)
# takes at its word.
COPYFILE_DISABLE=1 tar --no-mac-metadata --no-xattrs --no-acls --no-fflags --no-read-sparse -C "$OUT" -czf "$UPDATE" "$APP_NAME"
python3 - "$UPDATE" "$APP_NAME" <<'PY'
import sys, tarfile
archive, app = sys.argv[1:]
with tarfile.open(archive) as t:
    names = t.getnames()
if names[0] != app or not all(n == app or n.startswith(app + "/") for n in names):
    raise SystemExit("update archive must contain only the app bundle at its top level")
if any(n.startswith("._") or "/._" in n for n in names):
    raise SystemExit("update archive contains AppleDouble metadata entries")
print(f"update archive: {len(names)} entries, no metadata entries")
PY
python scripts/beta_update_signing.py sign "$UPDATE"

step "signed engine payload"
ENGINE_OUT="$OUT/engine"
rm -rf "$ENGINE_OUT" && mkdir -p "$ENGINE_OUT"
ENGINE_PREFIX="LocalSR-v$VERSION-macOS-arm64.engine.tar.gz"
ENGINE_MANIFEST="LocalSR-v$VERSION-macOS-arm64.engine-payload.json"
# The feed names the update form, which every updater since 0.4.0 reads.
ENGINE_UPDATE="LocalSR-v$VERSION-macOS-arm64.engine-update.json"
# Every file the engine unpacks; the app checks an installed engine against this signed list.
ENGINE_FILES="LocalSR-v$VERSION-macOS-arm64.engine-files.json"
ENGINE_STEM="LocalSR-v$VERSION-macOS-arm64"
ENGINE_CHUNKS="$ENGINE_STEM.engine-chunks.json.zst"
APP_CHUNKS="$ENGINE_STEM.app-chunks.json.zst"
python scripts/prepare_engine_payload.py --target macos-arm64-mps --output "$ENGINE_OUT" \
  --engine "$APP/Contents/Resources/engine" --version "$VERSION" --commit "$COMMIT" \
  --engine-id "$LOCALSR_ENGINE_ID"
cargo build --manifest-path desktop/src-tauri/Cargo.toml --release --features release-tools --bin engine-chunks
ENGINE_CHUNKS_BIN="$TARGET_DIR/release/engine-chunks"
# Verify the signed Mac app archive with the app's own Rust reader (step 0 release gate).
"$ENGINE_CHUNKS_BIN" verify-app-archive --archive "$UPDATE" --engine-files "$ENGINE_OUT/$ENGINE_FILES"
# Build and verify the content-defined engine chunk store (step 1).
"$ENGINE_CHUNKS_BIN" build --engine-dir "$APP/Contents/Resources/engine" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --out-dir "$ENGINE_OUT" --stem "$ENGINE_STEM" \
  > "$ENGINE_OUT/$ENGINE_STEM.engine-chunks.report.json"
"$ENGINE_CHUNKS_BIN" verify --index "$ENGINE_OUT/$ENGINE_CHUNKS" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --packs-dir "$ENGINE_OUT"
# Build and verify the content-defined macOS .app bundle chunk store (step 2).
rm -f "$OUT/$APP_CHUNKS" "$OUT/$APP_CHUNKS.sig" "$OUT/$ENGINE_STEM.app-chunks.pack-"* "$OUT/$ENGINE_STEM.app-chunks.report.json"
"$ENGINE_CHUNKS_BIN" build-app --app "$APP" --archive "$UPDATE" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --out-dir "$OUT" --stem "$ENGINE_STEM" \
  --version "$VERSION" --channel "beta" --target "darwin-aarch64-mps-native" \
  --backend "mps" --kind "native" --engine-id "$LOCALSR_ENGINE_ID" \
  --arch "aarch64" --executable-relpath "Contents/MacOS/localsr-next" \
  > "$OUT/$ENGINE_STEM.app-chunks.report.json"
"$ENGINE_CHUNKS_BIN" verify-app --index "$OUT/$APP_CHUNKS" --archive "$UPDATE" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --packs-dir "$OUT" \
  --verify-signing --expected-team-id "$TEAM_ID"
python scripts/beta_update_signing.py sign "$OUT/$APP_CHUNKS"
for file in "$ENGINE_OUT/$ENGINE_MANIFEST" "$ENGINE_OUT/$ENGINE_UPDATE" "$ENGINE_OUT/$ENGINE_FILES" "$ENGINE_OUT/$ENGINE_CHUNKS" "$ENGINE_OUT"/*.part-*; do
  python scripts/beta_update_signing.py sign "$file"
done

# The 0.5.2 incident (docs/postmortems/2026-11-23-updates-from-0.5.0.md): older releases'
# own updaters, built from their tags, must accept this engine package, and this host must
# start the engine they install. It works on links in its own folder, with a disposable key.
step "updates from older releases with their own update code"
thin_snapshots
require_free_gb 25 "update checks"
if [[ "${LOCALSR_ALL_OLDER_RELEASES:-0}" == "1" ]]; then
  UPGRADE_TAGS=$(python -c 'import sys; sys.path.insert(0, "scripts"); import upgrade_check; v = sys.argv[1]; print(" ".join(t for t in upgrade_check.OLDER_RELEASES if upgrade_check._older(t, v)))' "$VERSION")
else
  UPGRADE_TAGS=$(python -c 'import sys; sys.path.insert(0, "scripts"); import upgrade_check; print(" ".join(upgrade_check.bounded_releases_for("macos-arm64-mps", candidate_version=sys.argv[1])))' "$VERSION")
fi
if [[ -z "${UPGRADE_TAGS// /}" ]]; then
  echo "ERROR: no older releases selected for macos-arm64-mps upgrade_check" >&2
  exit 1
fi
for tag in $UPGRADE_TAGS; do
  thin_snapshots
  CARGO_INCREMENTAL=0 CARGO_PROFILE_TEST_DEBUG=0 \
    python scripts/upgrade_check.py --target macos-arm64-mps --payload "$ENGINE_OUT" \
    --app-archive "$UPDATE" --fetch-delta-seed --test-engine-delta \
    --from "$tag" --version "$VERSION" --work "$OUT/upgrade-check" \
    --cargo-target "$UPGRADE_CARGO_TARGET" \
    --probe-cache "$UPGRADE_PROBE_CACHE" \
    --prune-cargo-target
done
if [[ "${LOCALSR_ALL_OLDER_RELEASES:-0}" != "1" && -d "$UPGRADE_PROBE_CACHE" ]]; then
  python -c 'import pathlib, sys; sys.path.insert(0, "scripts"); import upgrade_check; upgrade_check._prune_unselected_probes(pathlib.Path(sys.argv[1]), tuple(sys.argv[2].split()), target_id="macos-arm64-mps")' "$UPGRADE_PROBE_CACHE" "$UPGRADE_TAGS"
fi
if [[ -d "$UPGRADE_CARGO_TARGET" ]]; then
  exec 8>"$UPGRADE_CARGO_TARGET/.cargo-target.lock"
  if python3 -c 'import fcntl, sys
try:
    fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)'; then
    rm -rf "$OUT/upgrade-check" "$UPGRADE_CARGO_TARGET/debug"
    python3 -c 'import fcntl; fcntl.flock(8, fcntl.LOCK_UN)'
  else
    rm -rf "$OUT/upgrade-check"
  fi
  exec 8>&-
else
  rm -rf "$OUT/upgrade-check"
fi

step "corresponding source and notices"
rm -rf "$OUT/source"
python scripts/build_source_bundle.py --inventory "$APP" --output "$OUT/source" --commit "$COMMIT" \
  --environment "$OUT/mac-environment.txt" \
  --media-source build/lgpl-media/dist/corresponding-source \
  --opencv-source build/lgpl-media/opencv/corresponding-source \
  --extra-source libraw=build/extra-sources/rawpy-0.28.0.tar.gz \
  --extra-source gcc-runtime=build/extra-sources/gcc-11.3.0-2.tar.gz > "$OUT/source-bundle.json"
# Every copyleft entry the gate matched needs its source in this bundle.
python scripts/verify_shipped_binaries.py "$APP" --platform macos --check-notices --previous-files "$OUT/previous-engine-files.json" --source-report "$OUT/source/manifest.json" --output "$OUT/shipped-binaries.json"
tar -C "$OUT" -czf "$OUT/LocalSR-v$VERSION-source-and-notices.tar.gz" source

step "checksums and feed entry"
(cd "$OUT" && shasum -a 256 "LocalSR-v$VERSION-macOS-arm64.dmg" "LocalSR-v$VERSION-macOS-arm64.app.tar.gz" "LocalSR-v$VERSION-macOS-arm64-portable.zip" "LocalSR-v$VERSION-source-and-notices.tar.gz" "$APP_CHUNKS" *.app-chunks.pack-* > SHA256SUMS)
(cd "$ENGINE_OUT" && shasum -a 256 "$ENGINE_MANIFEST" "$ENGINE_UPDATE" "$ENGINE_FILES" "$ENGINE_CHUNKS" *.engine-chunks.pack-* *.part-* >> "$OUT/SHA256SUMS")
python3 - "$OUT" "$VERSION" "$COMMIT" "$LOCALSR_ENGINE_ID" "$HOST_BASE" "$ENGINE_MANIFEST" "$ENGINE_UPDATE" "$ENGINE_FILES" "$ENGINE_CHUNKS" "$ENGINE_STEM.engine-chunks.pack-" "$APP_CHUNKS" "$ENGINE_STEM.app-chunks.pack-" <<'PY'
import datetime, hashlib, json, os, sys, tarfile
out, version, commit, engine_id, host, manifest_name, update_name, files_name, chunks_name, pack_prefix, app_chunks_name, app_pack_prefix = sys.argv[1:]

def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def download_file(path, name):
    return {
        "name": name,
        "url": f"{host}/{name}",
        "size": os.path.getsize(path),
        "sha256": sha256(path),
        "signature": open(path + ".sig").read().strip(),
    }

update = f"{out}/LocalSR-v{version}-macOS-arm64.app.tar.gz"
with tarfile.open(update) as archive:
    app_unpacked = sum(member.size for member in archive.getmembers())
manifest_path = f"{out}/engine/{manifest_name}"
manifest = json.load(open(manifest_path))
parts = [download_file(f"{out}/engine/{part['filename']}", part["filename"]) for part in manifest["parts"]]
pack_names = sorted(
    name for name in os.listdir(f"{out}/engine")
    if name.startswith(pack_prefix) and not name.endswith((".sig", ".sha256"))
)
app_pack_names = sorted(
    name for name in os.listdir(out)
    if name.startswith(app_pack_prefix) and not name.endswith((".sig", ".sha256"))
)
contract = {
    "channel": "beta",
    "backend": "mps",
    "kind": "native",
    "protocol": 1,
    "engine_id": engine_id,
    "size": os.path.getsize(update),
    "unpacked_size": app_unpacked + manifest["unpacked_bytes"],
    "sha256": sha256(update),
    "app_chunks": download_file(f"{out}/{app_chunks_name}", app_chunks_name),
    "app_packs": [{"name": pack, "url": f"{host}/{pack}"} for pack in app_pack_names],
    "engine": {
        "id": engine_id,
        "manifest": download_file(f"{out}/engine/{update_name}", update_name),
        "parts": parts,
        "files": download_file(f"{out}/engine/{files_name}", files_name),
        "chunks": download_file(f"{out}/engine/{chunks_name}", chunks_name),
        "packs": [{"name": pack, "url": f"{host}/{pack}"} for pack in pack_names],
    },
}
feed = {
    "version": version,
    "pub_date": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    "notes": os.environ.get("LOCALSR_FEED_NOTES")
    or f"LocalSR {version}. What changed: https://localsr.com/release-notes/",
    "platforms": {
        "darwin-aarch64-mps-native": {
            "url": f"{host}/LocalSR-v{version}-macOS-arm64.app.tar.gz",
            "signature": open(update + ".sig").read().strip(),
            "localsr": contract,
        }
    },
}
json.dump(feed, open(f"{out}/beta.json", "w"), indent=2)
open(f"{out}/beta.json", "a").write("\n")
json.dump({"version": version, "commit": commit, "engine_id": engine_id,
           "dmg_size": os.path.getsize(f"{out}/LocalSR-v{version}-macOS-arm64.dmg"),
           "update_size": os.path.getsize(update), "update_unpacked_size": app_unpacked,
           "engine_parts": [p["name"] for p in parts], "engine_unpacked_size": manifest["unpacked_bytes"]},
          open(f"{out}/release.json", "w"), indent=2)
print("feed entry written")
PY
# The app trusts the entry's version, channel and identity only as this signed statement says.
python scripts/beta_update_signing.py statement "$OUT/beta.json"

step "optional macOS B-tier (Labs) targets"
# B-tier targets never block an A-tier release or hotfix. Set LOCALSR_SKIP_LABS=1 for
# hotfixes; when enabled, a failure logs a warning and leaves the A-tier release intact.
if [[ "${LOCALSR_SKIP_LABS:-0}" == "1" ]]; then
  echo "skipping macOS B-tier (Labs) targets (LOCALSR_SKIP_LABS=1)"
else
  MACOS_BTIER_TARGETS=$(python3 scripts/release_targets.py --platform macos --tier B | python3 -c 'import json, sys; print(" ".join(t["id"] for t in json.load(sys.stdin).get("include", [])))')
  for btier_id in $MACOS_BTIER_TARGETS; do
    if [[ "$btier_id" == "macos-x86_64-cpu" ]]; then
      # Builds the Intel Mac edition and merges its entry into this release's feed.
      if ! scripts/release_macos_intel.sh --feed "$OUT/beta.json"; then
        echo "warning: macOS B-tier (Labs) target $btier_id failed; continuing with A-tier release" >&2
      fi
    else
      echo "note: macOS B-tier (Labs) target $btier_id has no release script; skipping" >&2
    fi
  done
fi

step "done"
cat "$OUT/SHA256SUMS"

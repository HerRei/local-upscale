#!/usr/bin/env bash
# Build, sign, notarize and package the LocalSR macOS x86_64 (Intel Mac legacy, CPU, Labs)
# edition under Rosetta on Apple silicon or natively on an Intel Mac, then merge its
# darwin-x86_64-cpu-native update entry into an existing release beta.json.
# Usage: scripts/release_macos_intel.sh [--dry-run] [--feed PATH] [--with-portable-zip]
# Never modifies arm64 artifacts; run after arm64 release artifacts are published and build
# folders are cleared (disk budget). Does not sign or run builds under --dry-run.
set -euo pipefail

DRY_RUN=0
FEED_ARG=""
WITH_PORTABLE_ZIP="${LOCALSR_PORTABLE_ZIP:-0}"

usage() {
  cat <<'EOF'
Usage: scripts/release_macos_intel.sh [--dry-run] [--feed PATH] [--with-portable-zip]

Options:
  --dry-run            Print every step and command without building, signing or writing files.
  --feed PATH          Existing beta.json to merge darwin-x86_64-cpu-native into (or LOCALSR_FEED_PATH).
  --with-portable-zip  Also build, notarize and smoke-test the optional x86_64 portable zip.
  -h, --help           Show this help text and exit.
EOF
}

while (($# > 0)); do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --feed)
      if (($# < 2)); then
        echo "--feed requires a path" >&2
        exit 2
      fi
      FEED_ARG="$2"
      shift 2
      ;;
    --with-portable-zip)
      WITH_PORTABLE_ZIP=1
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

cd "$(dirname "$0")/.."

if [[ "$DRY_RUN" != "1" && -z "${LOCALSR_LEADERBOARD_URL:-}" && "${LOCALSR_NO_LEADERBOARD:-}" != "1" ]]; then
  echo "Set LOCALSR_LEADERBOARD_URL or explicitly opt out with LOCALSR_NO_LEADERBOARD=1." >&2
  exit 1
fi

TARGET_ID="macos-x86_64-cpu"
RUST_TARGET="x86_64-apple-darwin"
PLATFORM_KEY="darwin-x86_64-cpu-native"
LOCK_FILE="requirements/locks/macos-x86_64-cpu.txt"
X86_VENV="${LOCALSR_X86_VENV:-$PWD/.venv-x86}"
X86_PY="$X86_VENV/bin/python"
if [[ -z "${DEVELOPER_DIR:-}" ]]; then
  if [[ "$DRY_RUN" == "1" ]]; then
    DEVELOPER_DIR="$(xcode-select -p 2>/dev/null || echo '/Applications/Xcode.app/Contents/Developer')"
  else
    DEVELOPER_DIR="$(xcode-select -p)"
  fi
fi
export DEVELOPER_DIR
RUSTUP_PREFIX="$(brew --prefix rustup 2>/dev/null || echo /opt/homebrew/opt/rustup)"
export PATH="$HOME/.cargo/bin:$RUSTUP_PREFIX/bin:$X86_VENV/bin:$PATH"

# The venv first: without it the python3 on PATH may be macOS's own, which has no tomllib.
if [[ "$DRY_RUN" != "1" && ! -x "$X86_PY" ]]; then
  echo "missing x86_64 venv python: $X86_PY (set LOCALSR_X86_VENV or create .venv-x86)" >&2
  exit 1
fi
VERSION=$(python3 -c 'import tomllib;print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])') || {
  echo "could not read the version from pyproject.toml: $(command -v python3) needs Python 3.11+ (tomllib)" >&2
  exit 1
}
SHORT_VERSION=${VERSION%%-*}
TEAM_ID="Z2TU844D84"
IDENTITY="Developer ID Application: Hermes Reisner ($TEAM_ID)"
PROFILE=LocalSR-Z2TU844D84-notary
OUT="$PWD/build/release-$VERSION-x86_64"
TARGET_DIR="${CARGO_TARGET_DIR:-desktop/src-tauri/target}"
TARGET_DIR="${TARGET_DIR%/}"
UPGRADE_CARGO_TARGET="$PWD/build/upgrade-check-target-x86_64"
UPGRADE_PROBE_CACHE="$PWD/build/upgrade-probe-cache"
FEED="${FEED_ARG:-${LOCALSR_FEED_PATH:-$PWD/build/release-$VERSION/beta.json}}"
APP_NAME="LocalSR.app"
APP="$OUT/$APP_NAME"
ENGINE_OUT="$OUT/engine"
ENGINE_STEM="LocalSR-v$VERSION-macOS-x86_64-Labs"
ENGINE_MANIFEST="$ENGINE_STEM.engine-payload.json"
ENGINE_UPDATE="$ENGINE_STEM.engine-update.json"
ENGINE_FILES="$ENGINE_STEM.engine-files.json"
ENGINE_CHUNKS="$ENGINE_STEM.engine-chunks.json.zst"
APP_CHUNKS="$ENGINE_STEM.app-chunks.json.zst"
DMG="$OUT/LocalSR-v$VERSION-macOS-x86_64-Labs.dmg"
UPDATE="$OUT/LocalSR-v$VERSION-macOS-x86_64-Labs.app.tar.gz"
PORTABLE="$OUT/LocalSR-v$VERSION-macOS-x86_64-Labs-portable.zip"
SOURCE_ARCHIVE="$OUT/LocalSR-v$VERSION-macOS-x86_64-source-and-notices.tar.gz"
HOST_BASE="https://github.com/HerRei/local-upscale/releases/download/v$VERSION"
RAWPY_EXTRA_SOURCE="build/extra-sources/LibRaw-0.21.4.tar.gz"
GCC_EXTRA_SOURCE="build/extra-sources/gcc-11.3.0-2.tar.gz"

step() {
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '\n==> [dry-run] %s\n' "$1"
  else
    printf '\n==> %s (%s)\n' "$1" "$(date +%H:%M:%S)"
  fi
}

run_cmd() {
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '+ '
    printf '%q ' "$@"
    printf '\n'
  else
    "$@"
  fi
}

run_x86_py() {
  run_cmd arch -x86_64 "$X86_PY" "$@"
}

thin_snapshots() {
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "+ tmutil thinlocalsnapshots <mount> 21474836480 4"
    return
  fi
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
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "+ check free disk space >= ${min_gb} GiB before ${phase}"
    return
  fi
  local avail_gb
  avail_gb=$(free_gb "$PWD")
  if (( avail_gb < min_gb )); then
    echo "not enough free disk space before $phase: ${avail_gb} GiB free, need at least ${min_gb} GiB" >&2
    exit 1
  fi
}

notarize() {
  local file="$1" report="$2"
  if [[ "$DRY_RUN" == "1" ]]; then
    run_cmd xcrun notarytool submit "$file" --keychain-profile "$PROFILE" --wait --output-format json
    echo "+ verify notarytool Accepted status in $report"
    return
  fi
  xcrun notarytool submit "$file" --keychain-profile "$PROFILE" --wait --output-format json > "$report"
  python3 -c "import json,sys; r=json.load(open(sys.argv[1])); print(r.get('status'), r.get('id')); sys.exit(0 if r.get('status')=='Accepted' else 1)" "$report"
}

COMPLETED=0
OWNED_RELEASE_LOCK=0
cleanup() {
  local rc=$?
  if [[ "$DRY_RUN" != "1" && "${OWNED_RELEASE_LOCK:-1}" == "1" ]]; then
    if [[ -d "$UPGRADE_CARGO_TARGET" ]]; then
      exec 8>"$UPGRADE_CARGO_TARGET/.cargo-target.lock"
      if python3 -c 'import fcntl, sys
try:
    fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)'; then
        rm -rf "$OUT/upgrade-check" "$UPGRADE_CARGO_TARGET/debug" "$UPGRADE_CARGO_TARGET/$RUST_TARGET/debug"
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
  if [[ "$rc" -eq 0 && "${COMPLETED:-0}" != "1" ]]; then
    exit 1
  fi
}

trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup EXIT

step "preflight checks (Intel Mac legacy edition, $TARGET_ID)"
if [[ "$WITH_PORTABLE_ZIP" == "1" ]]; then
  python3 - "$TARGET_ID" <<'PY' || exit 1
import json, pathlib, sys
target_id = sys.argv[1]
targets_path = pathlib.Path("ci/tauri-targets.json")
data = json.loads(targets_path.read_text(encoding="utf-8"))
entry = next((t for t in data.get("targets", []) if t.get("id") == target_id), None)
if not entry or entry.get("portable_zip") is not True:
    print(
        f"--with-portable-zip requested, but {target_id} does not enable portable_zip in ci/tauri-targets.json",
        file=sys.stderr,
    )
    sys.exit(1)
PY
fi
if [[ "$DRY_RUN" == "1" ]]; then
  echo "+ require committed tree (src desktop packaging scripts protocol pyproject.toml uv.lock requirements/locks/macos-x86_64-cpu.txt LICENSE LICENSE-EXCEPTIONS THIRD_PARTY_NOTICES.md)"
  echo "+ require existing release feed to merge into: $FEED"
  echo "+ require x86_64 venv at $X86_VENV (matching $LOCK_FILE)"
else
  mkdir -p "$OUT"
  exec 9>"$OUT/.release.lock"
  python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' || {
    echo "ERROR: another Intel Mac release build is already running in $OUT" >&2
    exit 1
  }
  OWNED_RELEASE_LOCK=1
  export LOCALSR_RELEASE_LOCK_OUT="$OUT"
  test -z "$(git status --porcelain -- src desktop packaging scripts protocol pyproject.toml uv.lock "$LOCK_FILE" LICENSE LICENSE-EXCEPTIONS THIRD_PARTY_NOTICES.md)" || {
    echo "uncommitted source changes" >&2
    exit 1
  }
  test -f "$FEED" || {
    echo "missing existing beta.json to merge into: $FEED (pass --feed PATH)" >&2
    exit 1
  }
  test -x "$X86_PY" || {
    echo "missing x86_64 venv python: $X86_PY" >&2
    exit 1
  }
fi
run_x86_py scripts/check_release_version.py
run_x86_py scripts/check_beta_readiness.py --require-beta-ready
run_x86_py scripts/check_desktop_architecture.py
run_x86_py scripts/export_desktop_catalog.py --check
run_x86_py scripts/check_catalog_urls.py --online
run_x86_py scripts/export_desktop_steps.py --check

# Every package of the x86_64 venv must be the locked release: same names, same versions,
# nothing missing and nothing extra. dmgbuild and its two dependencies only build the DMG
# and are not shipped; localsr is this checkout.
LOCK_ALLOW=(--allow localsr --allow dmgbuild --allow ds-store --allow mac-alias)
run_x86_py scripts/check_locked_environment.py --lock "$LOCK_FILE" "${LOCK_ALLOW[@]}"

thin_snapshots
require_free_gb "${LOCALSR_MIN_FREE_GB:-40}" "Intel Mac x86_64 release build"

for required in build/lgpl-media/dist/corresponding-source build/lgpl-media/opencv/corresponding-source \
  "$RAWPY_EXTRA_SOURCE" "$GCC_EXTRA_SOURCE"; do
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "+ require corresponding-source input: $required"
  else
    test -e "$required" || {
      echo "missing corresponding-source input: $required" >&2
      echo "Build the x86_64 media runtime here or copy build/lgpl-media and build/extra-sources." >&2
      exit 1
    }
  fi
done
run_x86_py scripts/fetch_extra_sources.py --platform macos-x86_64 --verify-only \
  --extra-source "libraw=$RAWPY_EXTRA_SOURCE" \
  --extra-source "gcc-runtime=$GCC_EXTRA_SOURCE"
if [[ "$DRY_RUN" == "1" ]]; then
  echo "+ verify dmgbuild is installed in $X86_VENV"
else
  arch -x86_64 "$X86_PY" -c 'import dmgbuild' 2>/dev/null || {
    echo "missing dmgbuild: uv pip install --python $X86_PY 'dmgbuild>=1.6.7,<2'" >&2
    exit 1
  }
fi
run_x86_py scripts/export_autopilot.py --release-check

if [[ "$DRY_RUN" == "1" ]]; then
  COMMIT="<HEAD>"
  LOCALSR_ENGINE_ID="macos-x86_64-cpu-<digest>"
  echo "+ export LOCALSR_UPDATE_PUBLIC_KEY=<packaging/updates/production.pub>"
  echo "+ export LOCALSR_UPDATE_BACKEND=cpu"
  echo "+ export LOCALSR_UPDATE_KIND=native"
  echo "+ export LOCALSR_BUILD_LABS=1"
  echo "+ export LOCALSR_OMIT_EDIT_RUNTIME=1"
  run_cmd python3 scripts/release_targets.py --update-env "$TARGET_ID" --commit "$COMMIT"
else
  COMMIT=$(git rev-parse HEAD)
  LOCALSR_UPDATE_PUBLIC_KEY="$(tr -d '\n' < packaging/updates/production.pub)"
  LOCALSR_UPDATE_BACKEND=cpu
  LOCALSR_UPDATE_KIND=native
  LOCALSR_BUILD_LABS=1
  LOCALSR_OMIT_EDIT_RUNTIME=1
  LOCALSR_ENGINE_ID="$(python3 scripts/release_targets.py --update-env "$TARGET_ID" --commit "$COMMIT" | sed -n 's/^LOCALSR_ENGINE_ID=//p')"
  export LOCALSR_UPDATE_PUBLIC_KEY LOCALSR_UPDATE_BACKEND LOCALSR_UPDATE_KIND LOCALSR_BUILD_LABS LOCALSR_OMIT_EDIT_RUNTIME LOCALSR_ENGINE_ID
  echo "commit $COMMIT engine $LOCALSR_ENGINE_ID"
fi

step "verify licensing-clean x86_64 media runtime"
run_x86_py scripts/verify_codec_allowlist.py --python-env "$X86_PY"
run_x86_py scripts/verify_opencv_api.py --python-env "$X86_PY"
if [[ "$DRY_RUN" == "1" ]]; then
  X86_PLATLIB="<x86_venv_platlib>"
else
  X86_PLATLIB="$(arch -x86_64 "$X86_PY" -c 'import sysconfig; print(sysconfig.get_paths()["platlib"])')"
fi
run_x86_py scripts/verify_macos_deployment.py --minimum 14.0 --tree "$X86_PLATLIB"
# Record the exact environment; build_source_bundle.py --environment ships it.
if [[ "$DRY_RUN" == "1" ]]; then
  echo "+ uv pip freeze --python $X86_PY > $OUT/mac-x86_64-environment.txt"
else
  uv pip freeze --python "$X86_PY" > "$OUT/mac-x86_64-environment.txt"
fi
# The recorded environment ships in the source bundle: it must be the lock too.
run_x86_py scripts/check_locked_environment.py --lock "$LOCK_FILE" \
  --freeze "$OUT/mac-x86_64-environment.txt" "${LOCK_ALLOW[@]}"

step "build x86_64 worker and app (no edit runtime)"
run_x86_py scripts/build_tauri_preview.py --target "$RUST_TARGET" --skip-checks --bundles app
if [[ "$DRY_RUN" == "1" ]]; then
  run_cmd rm -rf "$APP"
  run_cmd ditto "$TARGET_DIR/$RUST_TARGET/release/bundle/macos/$APP_NAME" "$APP"
else
  rm -rf "$APP" && ditto "$TARGET_DIR/$RUST_TARGET/release/bundle/macos/$APP_NAME" "$APP"
fi
run_cmd /usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $SHORT_VERSION" -c "Set :CFBundleVersion $SHORT_VERSION" "$APP/Contents/Info.plist"
run_x86_py scripts/verify_codec_allowlist.py --tree "$APP" --output "$OUT/app-policy.json"
# New native files since the previous release that match a review_on_new entry need a review.
run_x86_py scripts/previous_release_files.py --target macos-x86_64-cpu --output "$OUT/previous-engine-files.json"
run_x86_py scripts/verify_shipped_binaries.py "$APP" --platform macos --check-notices --previous-files "$OUT/previous-engine-files.json" --output "$OUT/shipped-binaries.json"
run_x86_py scripts/verify_macho_tree.py "$APP" --require x86_64 \
  --main "$APP/Contents/MacOS/localsr-next" --report "$OUT/macho-arch.json"
run_x86_py scripts/verify_macos_deployment.py --tree "$APP" --minimum 14.0

step "Developer ID signing and smoke tests"
run_x86_py scripts/sign_macos_keychain.py "$APP" --identity "$IDENTITY" --report "$OUT/signing-report.json"
run_x86_py packaging/smoke_worker.py --allow-mps-without-neural-engine \
  "$APP/Contents/Resources/engine/localsr-worker"
if [[ "$DRY_RUN" == "1" ]]; then
  echo "+ HOME=<temp> LOCALSR_SMOKE_REPORT=$OUT/host-smoke.json $APP/Contents/MacOS/localsr-next --headless-smoke-test"
else
  rm -f "$OUT/host-smoke.json"
  HOST_SMOKE_HOME=$(mktemp -d "${TMPDIR:-/tmp}/localsr-host-smoke-home.XXXXXX")
  (
    trap 'rm -rf "$HOST_SMOKE_HOME"' EXIT
    HOME="$HOST_SMOKE_HOME" LOCALSR_SMOKE_REPORT="$OUT/host-smoke.json" \
      "$APP/Contents/MacOS/localsr-next" --headless-smoke-test
  )
fi
run_x86_py scripts/smoke_tauri_installer.py --verify-report "$OUT/host-smoke.json" \
  --app "$APP" --expected-version "$VERSION" \
  --update-target "$TARGET_ID" --commit "$COMMIT"

step "notarize app"
if [[ "$DRY_RUN" == "1" ]]; then
  run_cmd ditto -c -k --keepParent "$APP" "$OUT/notarize-app.zip"
  notarize "$OUT/notarize-app.zip" "$OUT/notary-app.json"
  run_cmd rm -f "$OUT/notarize-app.zip"
else
  rm -f "$OUT/notarize-app.zip" && ditto -c -k --keepParent "$APP" "$OUT/notarize-app.zip"
  notarize "$OUT/notarize-app.zip" "$OUT/notary-app.json"
  rm -f "$OUT/notarize-app.zip"
fi
run_cmd xcrun stapler staple "$APP"
run_cmd xcrun stapler validate "$APP"
run_cmd spctl --assess --type execute --verbose=2 "$APP"

step "portable zip (optional)"
if [[ "$WITH_PORTABLE_ZIP" == "1" ]]; then
  run_x86_py scripts/make_portable_zip.py build --target "$TARGET_ID" --app "$APP" --out "$OUT"
  notarize "$PORTABLE" "$OUT/notary-portable.json"
  run_x86_py scripts/make_portable_zip.py smoke "$PORTABLE" --report "$OUT/portable-smoke.json"
else
  echo "skipping optional x86_64 portable zip (pass --with-portable-zip or set LOCALSR_PORTABLE_ZIP=1)"
fi

step "disk image ($DMG)"
run_x86_py scripts/make_macos_dmg.py --app "$APP" --out "$DMG" --volname "LocalSR $VERSION (Intel Labs)"
run_cmd codesign --force --sign "$IDENTITY" --timestamp "$DMG"
notarize "$DMG" "$OUT/notary-dmg.json"
run_cmd xcrun stapler staple "$DMG"
run_cmd xcrun stapler validate "$DMG"
run_cmd spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG"
run_x86_py scripts/verify_tauri_release_package.py "$DMG" --platform macos --architecture x86_64 \
  --report "$OUT/dmg-architecture.json"

step "signed update archive ($UPDATE)"
if [[ "$DRY_RUN" == "1" ]]; then
  echo "+ COPYFILE_DISABLE=1 tar --no-mac-metadata --no-xattrs --no-acls --no-fflags --no-read-sparse -C $OUT -czf $UPDATE $APP_NAME"
  echo "+ verify update archive has only $APP_NAME at top level and no AppleDouble entries"
else
  rm -f "$UPDATE" "$UPDATE.sig"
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
fi
run_x86_py scripts/beta_update_signing.py sign "$UPDATE"

step "signed engine payload and chunk stores ($PLATFORM_KEY)"
if [[ "$DRY_RUN" == "1" ]]; then
  run_cmd rm -rf "$ENGINE_OUT"
  run_cmd mkdir -p "$ENGINE_OUT"
else
  rm -rf "$ENGINE_OUT" && mkdir -p "$ENGINE_OUT"
fi
run_x86_py scripts/prepare_engine_payload.py --target "$TARGET_ID" --output "$ENGINE_OUT" \
  --engine "$APP/Contents/Resources/engine" --version "$VERSION" --commit "$COMMIT" \
  --engine-id "$LOCALSR_ENGINE_ID"
run_cmd cargo build --manifest-path desktop/src-tauri/Cargo.toml --release --features release-tools --bin engine-chunks
ENGINE_CHUNKS_BIN="$TARGET_DIR/release/engine-chunks"
run_cmd "$ENGINE_CHUNKS_BIN" verify-app-archive --archive "$UPDATE" --engine-files "$ENGINE_OUT/$ENGINE_FILES"
run_cmd "$ENGINE_CHUNKS_BIN" build --engine-dir "$APP/Contents/Resources/engine" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --out-dir "$ENGINE_OUT" --stem "$ENGINE_STEM"
run_cmd "$ENGINE_CHUNKS_BIN" verify --index "$ENGINE_OUT/$ENGINE_CHUNKS" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --packs-dir "$ENGINE_OUT"
# A re-run that makes fewer packs must not list the last run's extra ones.
run_cmd rm -f "$OUT/$APP_CHUNKS" "$OUT/$APP_CHUNKS.sig" "$OUT/$ENGINE_STEM.app-chunks.pack-"* "$OUT/$ENGINE_STEM.app-chunks.report.json"
run_cmd "$ENGINE_CHUNKS_BIN" build-app --app "$APP" --archive "$UPDATE" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --out-dir "$OUT" --stem "$ENGINE_STEM" \
  --version "$VERSION" --channel "beta" --target "$PLATFORM_KEY" \
  --backend "cpu" --kind "native" --engine-id "$LOCALSR_ENGINE_ID" \
  --arch "x86_64" --executable-relpath "Contents/MacOS/localsr-next"
run_cmd "$ENGINE_CHUNKS_BIN" verify-app --index "$OUT/$APP_CHUNKS" --archive "$UPDATE" \
  --engine-files "$ENGINE_OUT/$ENGINE_FILES" --packs-dir "$OUT" \
  --verify-signing --expected-team-id "$TEAM_ID"
run_x86_py scripts/beta_update_signing.py sign "$OUT/$APP_CHUNKS"
if [[ "$DRY_RUN" == "1" ]]; then
  echo "+ sign $ENGINE_MANIFEST, $ENGINE_UPDATE, $ENGINE_FILES, $ENGINE_CHUNKS and *.part-* in $ENGINE_OUT"
else
  for file in "$ENGINE_OUT/$ENGINE_MANIFEST" "$ENGINE_OUT/$ENGINE_UPDATE" "$ENGINE_OUT/$ENGINE_FILES" "$ENGINE_OUT/$ENGINE_CHUNKS" "$ENGINE_OUT"/*.part-*; do
    arch -x86_64 "$X86_PY" scripts/beta_update_signing.py sign "$file"
  done
fi

step "upgrade checks from older Intel releases"
thin_snapshots
if [[ -z "${LOCALSR_MIN_FREE_GB:-}" ]]; then
  require_free_gb 25 "Intel Mac update checks"
else
  require_free_gb "$(( LOCALSR_MIN_FREE_GB < 25 ? LOCALSR_MIN_FREE_GB : 25 ))" "Intel Mac update checks"
fi
if [[ "${LOCALSR_ALL_OLDER_RELEASES:-0}" == "1" ]]; then
  UPGRADE_EXPR='(t for t in upgrade_check.older_releases_for("macos-x86_64-cpu") if upgrade_check._older(t, sys.argv[1]))'
  UPGRADE_DELTA_ARGS=(--fetch-delta-seed --test-engine-delta)
else
  UPGRADE_EXPR='upgrade_check.bounded_releases_for("macos-x86_64-cpu", candidate_version=sys.argv[1])'
  UPGRADE_DELTA_ARGS=(--fetch-delta-seed --test-engine-delta --btier-delta-fallback)
fi
if [[ "$DRY_RUN" == "1" ]]; then
  UPGRADE_TAGS=$(python3 -c "import sys; sys.path.insert(0, 'scripts'); import upgrade_check; print(' '.join($UPGRADE_EXPR))" "$VERSION")
  INTEL_OLDER_CHECK=(python3)
else
  UPGRADE_TAGS=$(arch -x86_64 "$X86_PY" -c "import sys; sys.path.insert(0, 'scripts'); import upgrade_check; print(' '.join($UPGRADE_EXPR))" "$VERSION")
  INTEL_OLDER_CHECK=(arch -x86_64 "$X86_PY")
fi
if [[ -z "${UPGRADE_TAGS// /}" ]] && "${INTEL_OLDER_CHECK[@]}" -c 'import sys; sys.path.insert(0, "scripts"); import upgrade_check; sys.exit(0 if upgrade_check._older(upgrade_check.INTEL_MAC_MIN_RELEASE, sys.argv[1]) else 1)' "$VERSION"; then
  echo "ERROR: no older releases selected for macos-x86_64-cpu upgrade_check" >&2
  exit 1
fi
for tag in $UPGRADE_TAGS; do
  thin_snapshots
  CARGO_INCREMENTAL=0 CARGO_PROFILE_TEST_DEBUG=0 CARGO_BUILD_TARGET="$RUST_TARGET" \
    run_x86_py scripts/upgrade_check.py --target "$TARGET_ID" --payload "$ENGINE_OUT" \
    --app-archive "$UPDATE" "${UPGRADE_DELTA_ARGS[@]}" \
    --from "$tag" --version "$VERSION" --work "$OUT/upgrade-check" \
    --cargo-target "$UPGRADE_CARGO_TARGET" \
    --probe-cache "$UPGRADE_PROBE_CACHE" \
    --prune-cargo-target
done
if [[ "$DRY_RUN" != "1" && "${LOCALSR_ALL_OLDER_RELEASES:-0}" != "1" && -d "$UPGRADE_PROBE_CACHE" ]]; then
  arch -x86_64 "$X86_PY" -c 'import pathlib, sys; sys.path.insert(0, "scripts"); import upgrade_check; eligible = [t for t in upgrade_check.older_releases_for("macos-x86_64-cpu") if upgrade_check._older(t, sys.argv[3])]; keep = tuple(dict.fromkeys([*sys.argv[2].split(), *eligible[-4:]])); upgrade_check._prune_unselected_probes(pathlib.Path(sys.argv[1]), keep, target_id="macos-x86_64-cpu")' "$UPGRADE_PROBE_CACHE" "$UPGRADE_TAGS" "$VERSION"
fi
if [[ "$DRY_RUN" == "1" ]]; then
  run_cmd rm -rf "$OUT/upgrade-check" "$UPGRADE_CARGO_TARGET/debug" "$UPGRADE_CARGO_TARGET/$RUST_TARGET/debug"
elif [[ -d "$UPGRADE_CARGO_TARGET" ]]; then
  exec 8>"$UPGRADE_CARGO_TARGET/.cargo-target.lock"
  if python3 -c 'import fcntl, sys
try:
    fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)'; then
    rm -rf "$OUT/upgrade-check" "$UPGRADE_CARGO_TARGET/debug" "$UPGRADE_CARGO_TARGET/$RUST_TARGET/debug"
    python3 -c 'import fcntl; fcntl.flock(8, fcntl.LOCK_UN)'
  else
    rm -rf "$OUT/upgrade-check"
  fi
  exec 8>&-
else
  rm -rf "$OUT/upgrade-check"
fi

step "corresponding source and notices (x86_64)"
if [[ "$DRY_RUN" == "1" ]]; then
  run_cmd rm -rf "$OUT/source"
else
  rm -rf "$OUT/source"
fi
run_x86_py scripts/build_source_bundle.py --inventory "$APP" --output "$OUT/source" --commit "$COMMIT" \
  --environment "$OUT/mac-x86_64-environment.txt" \
  --media-source build/lgpl-media/dist/corresponding-source \
  --opencv-source build/lgpl-media/opencv/corresponding-source \
  --extra-source "libraw=$RAWPY_EXTRA_SOURCE" \
  --extra-source "gcc-runtime=$GCC_EXTRA_SOURCE"
# Every copyleft entry the gate matched needs its source in this bundle.
run_x86_py scripts/verify_shipped_binaries.py "$APP" --platform macos --check-notices --previous-files "$OUT/previous-engine-files.json" --source-report "$OUT/source/manifest.json" --output "$OUT/shipped-binaries.json"
run_cmd tar -C "$OUT" -czf "$SOURCE_ARCHIVE" source

step "checksums, merge feed entry and sign statements"
ENTRY_JSON="$OUT/intel-feed-entry.json"
if [[ "$DRY_RUN" == "1" ]]; then
  echo "+ write $OUT/SHA256SUMS-x86_64"
  echo "+ write $ENTRY_JSON for $PLATFORM_KEY ($UPDATE, $ENGINE_OUT/$ENGINE_UPDATE, $ENGINE_OUT/$ENGINE_FILES, $ENGINE_OUT/$ENGINE_CHUNKS, $OUT/$APP_CHUNKS)"
else
  (
    cd "$OUT"
    sums=("$(basename "$DMG")" "$(basename "$UPDATE")" "$(basename "$SOURCE_ARCHIVE")" "$APP_CHUNKS")
    if [[ "$WITH_PORTABLE_ZIP" == "1" && -f "$PORTABLE" ]]; then
      sums+=("$(basename "$PORTABLE")")
    fi
    sums+=(*.app-chunks.pack-*)
    shasum -a 256 "${sums[@]}" > SHA256SUMS-x86_64
  )
  (cd "$ENGINE_OUT" && shasum -a 256 -- "$ENGINE_MANIFEST" "$ENGINE_UPDATE" "$ENGINE_FILES" "$ENGINE_CHUNKS" *.engine-chunks.pack-* *.part-* >> "$OUT/SHA256SUMS-x86_64")
  python3 - "$OUT" "$VERSION" "$COMMIT" "$LOCALSR_ENGINE_ID" "$HOST_BASE" "$PLATFORM_KEY" "$ENGINE_MANIFEST" "$ENGINE_UPDATE" "$ENGINE_FILES" "$ENGINE_CHUNKS" "$ENGINE_STEM.engine-chunks.pack-" "$APP_CHUNKS" "$ENGINE_STEM.app-chunks.pack-" "$ENTRY_JSON" <<'PY'
import hashlib, json, os, sys, tarfile

(
    out,
    version,
    commit,
    engine_id,
    host,
    platform_key,
    manifest_name,
    update_name,
    files_name,
    chunks_name,
    pack_prefix,
    app_chunks_name,
    app_pack_prefix,
    entry_out,
) = sys.argv[1:]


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
        "signature": open(path + ".sig", encoding="utf-8").read().strip(),
    }


update = f"{out}/LocalSR-v{version}-macOS-x86_64-Labs.app.tar.gz"
with tarfile.open(update) as archive:
    app_unpacked = sum(member.size for member in archive.getmembers())
manifest = json.load(open(f"{out}/engine/{manifest_name}", encoding="utf-8"))
parts = [
    download_file(f"{out}/engine/{part['filename']}", part["filename"])
    for part in manifest["parts"]
]
pack_names = sorted(
    name
    for name in os.listdir(f"{out}/engine")
    if name.startswith(pack_prefix) and not name.endswith((".sig", ".sha256"))
)
app_pack_names = sorted(
    name
    for name in os.listdir(out)
    if name.startswith(app_pack_prefix) and not name.endswith((".sig", ".sha256"))
)
contract = {
    "channel": "beta",
    "backend": "cpu",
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
payload = {
    "version": version,
    "target": platform_key,
    "entry": {
        "url": f"{host}/LocalSR-v{version}-macOS-x86_64-Labs.app.tar.gz",
        "signature": open(update + ".sig", encoding="utf-8").read().strip(),
        "localsr": contract,
    },
}
json.dump(payload, open(entry_out, "w", encoding="utf-8"), indent=2)
open(entry_out, "a", encoding="utf-8").write("\n")
PY
fi
run_x86_py scripts/beta_update_signing.py merge-platform "$ENTRY_JSON" --feed "$FEED"

step "done"
if [[ "$DRY_RUN" != "1" ]]; then
  cat "$OUT/SHA256SUMS-x86_64"
fi
COMPLETED=1

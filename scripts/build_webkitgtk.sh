#!/usr/bin/env bash
# Build the pinned upstream WebKitGTK for the Linux AppImages, and check what ships.
#
#   scripts/build_webkitgtk.sh version                print the pinned version
#   scripts/build_webkitgtk.sh fetch FILE             download the pinned tarball to FILE, checked by SHA-256
#   scripts/build_webkitgtk.sh build OUT              build it; OUT gets webkitgtk-jammy.tar (its /usr install
#                                                     tree) and source/ (its corresponding source, see below)
#   scripts/build_webkitgtk.sh check-stage OUT        OUT/webkitgtk-jammy.tar is the pinned version, has the core
#                                                     files and needs at most glibc 2.35 and GLIBCXX_3.4.30
#   scripts/build_webkitgtk.sh install OUT            replace Ubuntu's WebKitGTK on this runner with OUT's build
#   scripts/build_webkitgtk.sh restore OUT            undo install: remove OUT's files, reinstall Ubuntu's packages
#   scripts/build_webkitgtk.sh check-appdir APPDIR OUT
#       every WebKitGTK file in the extracted AppImage APPDIR is the pinned build's (by GNU build-id),
#       and APPDIR carries the build's licence files (notice_files)
#   scripts/build_webkitgtk.sh check-symbols BINARY LIB...
#       every webkit_/jsc_ function BINARY imports is defined in one of LIB (for the .deb: 22.04's own)
#
# Why: the AppImages are built on Ubuntu 22.04 for the glibc 2.35 floor, and 22.04's own WebKitGTK
# (2.50.4) gets no more security updates (Ubuntu marks every later webkit2gtk CVE "Ignored" on
# jammy). WebKitGTK built for a newer Ubuntu needs a newer glibc, so the pinned upstream release
# (packaging/linux/webkitgtk.json) is built here, on 22.04, with 22.04's gcc-12 and the build
# dependencies of 22.04's own webkit2gtk package, in the same /usr/lib/x86_64-linux-gnu layout, so
# Tauri's AppImage bundler finds the helper processes where it looks for them.
#
# Off, because 22.04 lacks the libraries or has them too old, and the app's web view never needs
# them (it shows only its own files and PNG/JPEG previews the app writes): speech synthesis,
# JPEG XL, AVIF, libbacktrace. GObject introspection, documentation, the WebDriver and the
# MiniBrowser are off as well: the AppImage bundles none of them. Media playback (GStreamer)
# stays on, as the video compare views use it.
#
# The source/ directory is what LGPL-2.1 section 6 asks for with the binaries: the exact upstream
# tarball, the patches, this script and the pin, the build log's configuration (BUILD-INFO.txt)
# and WebKitGTK's licence texts as upstream ships them. build_source_bundle.py copies it into each
# AppImage's corresponding-source bundle.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/.." && pwd)
pin=${LOCALSR_WEBKITGTK_PIN:-$root/packaging/linux/webkitgtk.json}
tarname=webkitgtk-jammy.tar
core_files=(libwebkit2gtk-4.1.so.0 libjavascriptcoregtk-4.1.so.0 WebKitWebProcess WebKitNetworkProcess)
# The licence files the AppImage carries for the pinned build, paths inside the tarball: WebKit's
# own, and those of the third-party code the configured build compiles in. With the GTK port's
# defaults that is ANGLE (WebGL) with xxHash, Skia (USE_SKIA) with skcms, pdf.js (ENABLE_PDFJS:
# its viewer, CMaps, ICC profile, standard fonts and the JBIG2/OpenJPEG decoders, built in as
# resources) and libsysprof-capture (USE_SYSPROF_CAPTURE, the build host's static copy or
# WebKit's own). xdgmime is LGPL-2.0-or-later like WebCore. ANGLE's Chromium zlib wrapper
# points to Chromium's LICENSE, which is not in the tarball; THIRD_PARTY_NOTICES.md quotes it.
# gtest and unifdef are build and test tools only. Outside Source/ThirdParty, WTF compiles in
# double-conversion (dtoa), fast_float, dragonbox, simdutf, SIMDe and code from libc++ and LLVM,
# with ICU's headers; JavaScriptCore compiles in Zydis and Zycore (the x86_64 JIT disassembler)
# and Temporal code from temporal_rs and ICU4X; and the Web Inspector, which WebKitGTK builds in
# as resources, carries CodeMirror, Esprima, three.js and Microsoft's CSS documentation data.
# "install" copies these to $notice_dir, with $file_notices (every source file's own copyright
# lines, see webkitgtk_file_notices.py), and build_tauri_preview.py copies that folder into the
# AppDir; check-appdir checks it is there.
notice_files=(Source/WebCore/LICENSE-LGPL-2.1 Source/WebCore/LICENSE-LGPL-2 Source/WebCore/LICENSE-APPLE
  Source/JavaScriptCore/COPYING.LIB
  Source/WTF/LICENSE-dragonbox.txt Source/WTF/LICENSE-libc++.txt Source/WTF/LICENSE-LLVM.txt
  Source/WTF/LICENSE-simde.txt Source/WTF/icu/LICENSE Source/WTF/wtf/dtoa/LICENSE
  Source/WTF/wtf/fast_float/LICENSE Source/WTF/wtf/simdutf/LICENSE-simdutf.txt
  Source/JavaScriptCore/disassembler/zydis/LICENSE-zydis.txt
  Source/JavaScriptCore/disassembler/zydis/LICENSE-zycore.txt
  Source/JavaScriptCore/runtime/temporal/core/LICENSE-icu4x.txt
  Source/JavaScriptCore/runtime/temporal/core/LICENSE-temporal_rs.txt
  Source/WebInspectorUI/UserInterface/External/CodeMirror/LICENSE
  Source/WebInspectorUI/UserInterface/External/CSSDocumentation/LICENSE
  Source/WebInspectorUI/UserInterface/External/Esprima/LICENSE
  Source/WebInspectorUI/UserInterface/External/three.js/LICENSE
  Source/ThirdParty/ANGLE/LICENSE Source/ThirdParty/ANGLE/src/common/third_party/xxhash/LICENSE
  Source/ThirdParty/skia/LICENSE Source/ThirdParty/skia/modules/skcms/LICENSE
  Source/ThirdParty/pdfjs/LICENSE Source/ThirdParty/pdfjs/web/cmaps/LICENSE
  Source/ThirdParty/pdfjs/web/iccs/LICENSE
  Source/ThirdParty/pdfjs/web/standard_fonts/LICENSE_FOXIT
  Source/ThirdParty/pdfjs/web/standard_fonts/LICENSE_LIBERATION
  Source/ThirdParty/pdfjs/web/wasm/LICENSE_JBIG2 Source/ThirdParty/pdfjs/web/wasm/LICENSE_PDFJS_JBIG2
  Source/ThirdParty/pdfjs/web/wasm/LICENSE_OPENJPEG Source/ThirdParty/pdfjs/web/wasm/LICENSE_PDFJS_OPENJPEG
  Source/ThirdParty/libsysprof-capture/COPYING)
notice_dir=/usr/share/doc/webkitgtk-localsr
file_notices=WebKitGTK-file-notices.txt
# Ubuntu 22.04's packages that own the files the pinned build replaces.
ubuntu_packages=(libwebkit2gtk-4.1-dev libjavascriptcoregtk-4.1-dev libwebkit2gtk-4.1-0 libjavascriptcoregtk-4.1-0
  gir1.2-webkit2-4.1 gir1.2-javascriptcoregtk-4.1)

field() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$pin" "$1"; }
die() { echo "::error::build_webkitgtk: $*" >&2; exit 1; }
usage() { sed -n '3,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }
build_id() { readelf -n "$1" 2> /dev/null | sed -n 's/.*Build ID: //p' | head -n 1; }
is_elf() { [[ -f "$1" ]] && [[ "$(head -c 4 "$1" | od -An -tx1 | tr -d ' \n')" == 7f454c46 ]]; }

version=$(field version)
url=$(field url)
sha=$(field sha256)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "bad version '$version' in $pin"
[[ "$sha" =~ ^[0-9a-f]{64}$ ]] || die "bad sha256 in $pin"
[[ "$url" == "https://webkitgtk.org/releases/webkitgtk-$version.tar.xz" ]] ||
  die "url in $pin is not webkitgtk.org's webkitgtk-$version.tar.xz"
patches=()
while IFS= read -r line; do patches+=("$line"); done < <(python3 -c 'import json, sys; [print(p) for p in json.load(open(sys.argv[1]))["patches"]]' "$pin")

case "${1:-}" in
  version)
    echo "$version"
    ;;

  fetch)
    out=${2:?$(usage)}
    mkdir -p "$(dirname "$out")"
    if [[ -f "$out" ]] && [[ "$(sha256sum < "$out" | cut -d' ' -f1)" == "$sha" ]]; then
      echo "build_webkitgtk: $out already is webkitgtk-$version.tar.xz"
      exit 0
    fi
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 10 --connect-timeout 30 --max-time 900 -o "$out.part" "$url"
    actual=$(sha256sum < "$out.part" | cut -d' ' -f1)
    [[ "$actual" == "$sha" ]] || { rm -f "$out.part"; die "$url has SHA-256 $actual, pinned $sha"; }
    mv "$out.part" "$out"
    echo "build_webkitgtk: webkitgtk-$version.tar.xz, SHA-256 $actual as pinned"
    ;;

  build)
    out=${2:?$(usage)}
    [[ "$(uname -s)/$(uname -m)" == Linux/x86_64 ]] || die "builds only on Linux x86_64 (the ubuntu-22.04 runner)"
    [[ "$(getconf GNU_LIBC_VERSION)" == "glibc 2.35" ]] ||
      die "build on glibc 2.35 (Ubuntu 22.04) so the AppImage's floor holds, not $(getconf GNU_LIBC_VERSION)"
    export DEBIAN_FRONTEND=noninteractive
    # apt-get build-dep needs source indices, which the runner does not enable.
    sed -n 's/^deb /deb-src /p' /etc/apt/sources.list | sudo tee /etc/apt/sources.list.d/webkitgtk-src.list > /dev/null
    [[ -s /etc/apt/sources.list.d/webkitgtk-src.list ]] || die "no deb line in /etc/apt/sources.list"
    apt_opts=(-o Acquire::Retries=3)
    for attempt in 1 2 3; do
      if sudo apt-get "${apt_opts[@]}" update -qq &&
        sudo apt-get "${apt_opts[@]}" build-dep -y -qq webkit2gtk &&
        sudo apt-get "${apt_opts[@]}" install -y -qq --no-install-recommends \
          gcc-12 g++-12 cmake ninja-build ruby perl curl xz-utils pkg-config patch binutils; then
        break
      fi
      [[ $attempt -lt 3 ]] || die "apt failed three times"
      sleep 30
    done

    work=${LOCALSR_WEBKITGTK_WORK:-$(mktemp -d)}
    mkdir -p "$work" "$out/source/licences"
    "$0" fetch "$out/source/webkitgtk-$version.tar.xz"
    rm -rf "$work/src" "$work/build" "$work/stage"
    mkdir -p "$work/src"
    tar -xf "$out/source/webkitgtk-$version.tar.xz" -C "$work/src" --strip-components=1
    for p in "${patches[@]}"; do
      patch -d "$work/src" -p1 --forward < "$root/$p"
      cp "$root/$p" "$out/source/"
    done
    mapfile -t cmake_args < <(python3 -c 'import json, sys; [print(a) for a in json.load(open(sys.argv[1]))["cmake_args"]]' "$pin")
    CC=gcc-12 CXX=g++-12 cmake -S "$work/src" -B "$work/build" "${cmake_args[@]}"
    jobs=${LOCALSR_WEBKITGTK_JOBS:-$(nproc)}
    echo "build_webkitgtk: building WebKitGTK $version with $(g++-12 --version | head -n 1), -j$jobs"
    start=$(date +%s)
    cmake --build "$work/build" -j "$jobs"
    DESTDIR="$work/stage" cmake --install "$work/build" > /dev/null
    tar -cf "$out/$tarname" -C "$work/stage" usr
    # The corresponding source: tarball and patches (above), the recipe and the licence texts.
    cp "$root/scripts/build_webkitgtk.sh" "$pin" "$out/source/"
    for f in "${notice_files[@]}"; do
      cp "$work/src/$f" "$out/source/licences/$(echo "$f" | tr / _)"
    done
    python3 "$root/scripts/webkitgtk_file_notices.py" "$out/source/webkitgtk-$version.tar.xz" \
      "$out/source/licences/$file_notices"
    {
      echo "WebKitGTK $version for the LocalSR Linux AppImages"
      echo "Source: $url (SHA-256 $sha), patched with: ${patches[*]##*/}"
      # shellcheck disable=SC1091
      echo "Built on: $(. /etc/os-release && echo "$PRETTY_NAME"), $(getconf GNU_LIBC_VERSION), $(g++-12 --version | head -n 1)"
      echo "Build dependencies: apt-get build-dep webkit2gtk (Ubuntu 22.04's source package) and gcc-12 g++-12"
      echo "Configure: CC=gcc-12 CXX=g++-12 cmake -S webkitgtk-$version -B build ${cmake_args[*]}"
      echo "Build: cmake --build build && DESTDIR=stage cmake --install build"
      echo "Build time: $(( ($(date +%s) - start) / 60 )) min with -j$jobs"
      echo "Installed by LocalSR's CI over Ubuntu 22.04's libwebkit2gtk-4.1-0 before Tauri bundles the AppImage."
      echo "To relink or rebuild: run scripts/build_webkitgtk.sh build OUT on Ubuntu 22.04 with this pin."
    } > "$out/source/BUILD-INFO.txt"
    if [[ -z "${LOCALSR_WEBKITGTK_WORK:-}" ]]; then rm -rf "$work"; fi
    "$0" check-stage "$out"
    echo "build_webkitgtk: WebKitGTK $version in $out/$tarname ($(du -h "$out/$tarname" | cut -f1))"
    ;;

  check-stage)
    out=${2:?$(usage)}
    [[ -f "$out/$tarname" ]] || die "no $out/$tarname"
    [[ -f "$out/source/webkitgtk-$version.tar.xz" ]] || die "no source tarball in $out/source"
    [[ "$(sha256sum < "$out/source/webkitgtk-$version.tar.xz" | cut -d' ' -f1)" == "$sha" ]] ||
      die "$out/source/webkitgtk-$version.tar.xz is not the pinned tarball"
    stage=$(mktemp -d)
    trap 'rm -rf "$stage"' EXIT
    tar -xf "$out/$tarname" -C "$stage"
    pc=$(find "$stage" -name webkit2gtk-4.1.pc -print -quit)
    [[ -n "$pc" ]] || die "no webkit2gtk-4.1.pc in $out/$tarname"
    got=$(sed -n 's/^Version: //p' "$pc" | head -n 1)
    [[ "$got" == "$version" ]] || die "the build is WebKitGTK $got, pinned $version"
    for name in "${core_files[@]}"; do
      [[ -n "$(find "$stage" -name "$name" -print -quit)" ]] || die "no $name in $out/$tarname"
    done
    python3 "$root/scripts/verify_appimage_libc.py" "$stage"
    # gcc-12's libstdc++ is GLIBCXX_3.4.30, which Ubuntu 22.04 and Debian 12 have.
    newest=$(find "$stage" -type f -print0 | while IFS= read -r -d '' f; do
      if is_elf "$f"; then objdump -T "$f" 2> /dev/null | grep -o 'GLIBCXX_3\.4\.[0-9]*' || true; fi
    done | sort -t. -k3,3n | tail -n 1)
    if [[ -n "$newest" ]] && (( ${newest##*.} > 30 )); then die "the build needs $newest, newer than GLIBCXX_3.4.30"; fi
    echo "build_webkitgtk: WebKitGTK $got, glibc 2.35 and ${newest:-no GLIBCXX} at most; libwebkit2gtk needs:"
    readelf -d "$(find "$stage" -name libwebkit2gtk-4.1.so.0 -print -quit)" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/  \1/p' | tr '\n' ' '
    echo
    ;;

  install)
    out=${2:?$(usage)}
    "$0" check-stage "$out" > /dev/null
    # Nothing may still claim the replaced files: build_source_bundle.py would ship Ubuntu's 2.50.4
    # source for them, and verify_shipped_binaries.py --verify-dpkg would attribute them to Ubuntu.
    # --force-depends leaves apt with unmet dependencies until "restore" reinstalls them, so no
    # apt-get install may run in between.
    installed=()
    for p in "${ubuntu_packages[@]}"; do
      if [[ "$(dpkg-query -W -f='${Status}' "$p" 2> /dev/null || true)" == "install ok installed" ]]; then installed+=("$p"); fi
    done
    printf '%s\n' "${installed[@]}" > "$out/removed-packages.txt"
    if [[ ${#installed[@]} -gt 0 ]]; then sudo dpkg --remove --force-depends "${installed[@]}"; fi
    sudo tar --no-same-owner -xf "$out/$tarname" -C /
    sudo ldconfig
    # The licence files, read from the pinned tarball (a cached build may predate the list).
    notices=$(mktemp -d)
    tar -xJf "$out/source/webkitgtk-$version.tar.xz" -C "$notices" --strip-components=1 \
      "${notice_files[@]/#/webkitgtk-$version/}"
    sudo rm -rf "$notice_dir"
    sudo mkdir -p "$notice_dir"
    for f in "${notice_files[@]}"; do
      sudo cp "$notices/$f" "$notice_dir/$(echo "$f" | tr / _)"
    done
    python3 "$root/scripts/webkitgtk_file_notices.py" "$out/source/webkitgtk-$version.tar.xz" "$notices/$file_notices"
    sudo cp "$notices/$file_notices" "$notice_dir/$file_notices"
    rm -rf "$notices"
    got=$(pkg-config --modversion webkit2gtk-4.1)
    [[ "$got" == "$version" ]] || die "pkg-config reports WebKitGTK $got after the install, pinned $version"
    # Every library the build links must be on this runner (Ubuntu's WebKitGTK packages pulled
    # in their dependencies, and those stay): the host links against it and linuxdeploy bundles them.
    lib=/usr/lib/x86_64-linux-gnu
    missing=$(ldd "$lib/libwebkit2gtk-4.1.so.0" "$lib/libjavascriptcoregtk-4.1.so.0" \
      "$lib/webkit2gtk-4.1/WebKitWebProcess" "$lib/webkit2gtk-4.1/WebKitNetworkProcess" |
      awk '/not found/ {print $1}' | sort -u | tr '\n' ' ')
    [[ -z "$missing" ]] || die "the pinned build needs libraries this runner lacks: $missing"
    for name in libwebkit2gtk-4.1.so.0 libjavascriptcoregtk-4.1.so.0 webkit2gtk-4.1/WebKitWebProcess; do
      if dpkg -S "/usr/lib/x86_64-linux-gnu/$name" > /dev/null 2>&1; then
        die "a dpkg package still claims /usr/lib/x86_64-linux-gnu/$name"
      fi
    done
    echo "build_webkitgtk: WebKitGTK $version installed over Ubuntu's (removed: ${installed[*]:-none})"
    ;;

  restore)
    out=${2:?$(usage)}
    [[ -f "$out/removed-packages.txt" ]] || die "no $out/removed-packages.txt: install did not run"
    # Remove every file and link the pinned build installed, so ldconfig cannot point a soname
    # back at it, then put Ubuntu's own packages back.
    tar -tf "$out/$tarname" | while IFS= read -r entry; do
      target="/$entry"
      if [[ -L "$target" || -f "$target" ]]; then sudo rm -f "$target"; fi
    done
    sudo rm -rf "$notice_dir"
    mapfile -t removed < "$out/removed-packages.txt"
    if [[ ${#removed[@]} -gt 0 ]]; then
      sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "${removed[@]}"
    fi
    sudo ldconfig
    sudo apt-get check
    got=$(pkg-config --modversion webkit2gtk-4.1)
    [[ "$got" != "$version" ]] || die "pkg-config still reports the pinned $version after the restore"
    echo "build_webkitgtk: Ubuntu's WebKitGTK $got is back (reinstalled: ${removed[*]:-none})"
    ;;

  check-appdir)
    appdir=${2:?$(usage)}
    out=${3:?$(usage)}
    stage=$(mktemp -d)
    trap 'rm -rf "$stage"' EXIT
    tar -xf "$out/$tarname" -C "$stage"
    declare -A pinned=()
    while IFS= read -r -d '' f; do
      real=$(readlink -f "$f")
      is_elf "$real" || continue
      id=$(build_id "$real")
      [[ -n "$id" ]] || die "${f#"$stage"} in $out/$tarname has no GNU build-id"
      pinned[$(basename "$f")]=$id
    done < <(find "$stage" \( -type f -o -type l \) -print0)
    declare -A seen=()
    status=0
    while IFS= read -r -d '' f; do
      name=$(basename "$f")
      rel=${f#"$appdir/"}
      if [[ -z "${pinned[$name]:-}" ]]; then
        case "$rel" in
          *webkit2gtk-4.1/* | *libwebkit2gtk-4.1.* | *libjavascriptcoregtk-4.1.*)
            echo "::error::build_webkitgtk: the AppImage bundles $rel, which the pinned build does not install" >&2
            status=1 ;;
        esac
        continue
      fi
      is_elf "$f" || continue
      id=$(build_id "$f")
      if [[ "$id" != "${pinned[$name]}" ]]; then
        echo "::error::build_webkitgtk: the AppImage bundles $rel with build-id ${id:-none}, not the pinned build's ${pinned[$name]}" >&2
        status=1
      fi
      seen[$name]=1
    done < <(find "$appdir" -type f -print0)
    for name in "${core_files[@]}"; do
      [[ -n "${seen[$name]:-}" ]] || { echo "::error::build_webkitgtk: the AppImage bundles no $name" >&2; status=1; }
    done
    for f in "${notice_files[@]}" "$file_notices"; do
      notice="usr/share/doc/${notice_dir##*/}/$(echo "$f" | tr / _)"
      [[ -s "$appdir/$notice" ]] || { echo "::error::build_webkitgtk: the AppImage lacks the licence file $notice" >&2; status=1; }
    done
    [[ $status -eq 0 ]] || exit 1
    echo "build_webkitgtk: the AppImage's WebKitGTK files are the pinned $version build's: ${!seen[*]}"
    ;;

  check-symbols)
    binary=${2:?$(usage)}
    shift 2
    [[ $# -gt 0 ]] || usage
    imports=$(nm -D --undefined-only "$binary" | awk '{print $NF}' | sed 's/@.*//' | grep -E '^(webkit|jsc)_' | sort -u || true)
    [[ -n "$imports" ]] || die "$binary imports no webkit_ or jsc_ function"
    defined=$(for lib in "$@"; do nm -D --defined-only "$lib" | awk '{print $NF}' | sed 's/@.*//'; done | sort -u)
    missing=$(comm -23 <(printf '%s\n' "$imports") <(printf '%s\n' "$defined"))
    [[ -z "$missing" ]] || die "$binary imports WebKitGTK functions the given libraries lack: $(tr '\n' ' ' <<< "$missing")"
    echo "build_webkitgtk: all $(wc -l <<< "$imports") webkit_/jsc_ functions $(basename "$binary") imports are in $*"
    ;;

  *)
    usage
    ;;
esac

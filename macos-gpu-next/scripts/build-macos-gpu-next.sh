#!/usr/bin/env bash
#
# Build the macOS arm64 libmpv + libplacebo OpenGL (gpu-next) XCFramework bundle.
#
# Stages:
#   1. Nix builds libmpv and dependency dylibs (aarch64-darwin) from pinned
#      inputs (macos-gpu-next/nix/versions.nix + flake.lock).
#   2. Host Xcode tools (install_name_tool, otool, vtool, xcodebuild, plutil)
#      rewrite dylib ids to @rpath, assemble .framework / .xcframework
#      bundles, compute the manifest (versions + real sha256), and write the
#      version-isolated archive + rollback symlink.
#
# Outputs are version-isolated under
#   macos-gpu-next/out/<bundleBaseName>_<bundleVersion>/
# Old archives are never deleted; `libmpv-xcframeworks-current` is repointed
# on success and old version directories remain for rollback.
#
# Environment:
#   MPV_XCFRAMEWORK_VERSION  override bundleVersion (default from versions.nix)
#   OUT_DIR                  override output root (default macos-gpu-next/out)
#   NIX_BIN                  nix binary (default /nix/var/nix/profiles/default/bin/nix)
#   SKIP_NIX_PREFETCH        set to 1 to skip the TUNA mirror prefetch helper
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
FLAKE_DIR="$ROOT"
OUT_ROOT="${OUT_DIR:-$FLAKE_DIR/out}"
NIX_BIN="${NIX_BIN:-/nix/var/nix/profiles/default/bin/nix}"
NIX_FLAGS=(--extra-experimental-features 'nix-command flakes')
TUNA_STORE="https://mirrors.tuna.tsinghua.edu.cn/nix-channels/store"

require_tool() {
  command -v "$1" >/dev/null 2>&1 || { echo "error: required tool not found: $1" >&2; exit 1; }
}

for t in xcodebuild install_name_tool otool vtool plutil shasum python3; do
  require_tool "$t"
done

[[ "$(uname -m)" == "arm64" ]] || { echo "error: this pipeline builds arm64 only; host is $(uname -m)" >&2; exit 1; }
[[ -x "$NIX_BIN" ]] || { echo "error: nix not found at $NIX_BIN (set NIX_BIN)" >&2; exit 1; }

# Read the pinned values from versions.nix via nix.
read_version() {
  "$NIX_BIN" "${NIX_FLAGS[@]}" eval --raw --impure --expr "let v = import $FLAKE_DIR/nix/versions.nix; in v.$1"
}
BUNDLE_BASENAME="$(read_version bundleBaseName)"
BUNDLE_VERSION="$(read_version bundleVersion)"
MIN_OS_VERSION="$(read_version minOSVersion)"
BUNDLE_VERSION="${MPV_XCFRAMEWORK_VERSION:-$BUNDLE_VERSION}"
BUNDLE_NAME="${BUNDLE_BASENAME}_${BUNDLE_VERSION}"

echo "== Building libs with Nix (aarch64-darwin) for $BUNDLE_NAME"

# Optionally prefetch the dependency closure from the TUNA cache when
# cache.nixos.org is unreachable (mirror-limited environments). Failures are
# ignored: `nix build` will then build whatever is missing locally.
if [[ "${SKIP_NIX_PREFETCH:-0}" != "1" ]]; then
  "$NIX_BIN" "${NIX_FLAGS[@]}" build --dry-run --json --option substitute false \
    "path:$FLAKE_DIR#libs" 2>/dev/null | python3 -c '
import json,sys,os,subprocess
d=json.load(sys.stdin)
outs=[o for x in d for o in x.get("outputs",{}).values() if o]
missing=[o for o in outs if not os.path.exists(o)]
if missing:
    print(f"  prefetching {len(missing)} paths from TUNA mirror...", file=sys.stderr)
    for i in range(0,len(missing),80):
        subprocess.run(["'"$NIX_BIN"'","--extra-experimental-features","nix-command","copy","--from","'"$TUNA_STORE"'"]+missing[i:i+80], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
' || true
fi

LIBS_OUT="$("$NIX_BIN" "${NIX_FLAGS[@]}" build "path:$FLAKE_DIR#libs" --print-out-paths --no-link 2>/dev/null | tail -1)"
[[ -d "$LIBS_OUT/lib" ]] || { echo "error: nix libs output has no lib/: $LIBS_OUT" >&2; exit 1; }
echo "  libs: $LIBS_OUT"

echo "== Staging $BUNDLE_NAME"
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/libmpv-gpu-next.XXXXXX")"
trap 'chmod -R u+w "$STAGE" 2>/dev/null || true; rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/libs"
# Copy dylibs and normalise names: libfoo.N.M.dylib -> libfoo.dylib, but keep
# the real versioned name for the framework binary (we set the id anyway).
cp -R "$LIBS_OUT/lib/." "$STAGE/libs/"
cp -R "$LIBS_OUT/include" "$STAGE/include"

python3 "$SCRIPT_DIR/build_xcframeworks.py" \
  --libs "$STAGE/libs" \
  --include-dir "$STAGE/include/mpv" \
  --work "$STAGE/work" \
  --min-os "$MIN_OS_VERSION"

# Collect the produced framework + xcframework dirs.
mkdir -p "$OUT_ROOT/$BUNDLE_NAME"
STAGE_FW="$STAGE/work/frameworks"
STAGE_XCF="$STAGE/work/xcframeworks"
chmod -R u+w "$OUT_ROOT/$BUNDLE_NAME" 2>/dev/null || true
rm -rf "$OUT_ROOT/$BUNDLE_NAME/"*
cp -R "$STAGE_FW/." "$OUT_ROOT/$BUNDLE_NAME/"
cp -R "$STAGE_XCF/." "$OUT_ROOT/$BUNDLE_NAME/"

# License texts from the pinned sources when they are already available
# locally (offline-friendly). Never force a network fetch just for notices.
echo "== Collecting licenses"
LICENSES_DIR="$OUT_ROOT/$BUNDLE_NAME/licenses"
mkdir -p "$LICENSES_DIR"
copy_license() { local dst="$LICENSES_DIR/$(basename "$2")"; rm -f "$dst"; cp "$1" "$dst"; chmod u+w "$dst"; }
MPV_LICENSE_SRC=""
for candidate in "$ROOT/upstream/LICENSE.txt" "$ROOT/LICENSE"; do
  if [[ -f "$candidate" ]]; then MPV_LICENSE_SRC="$candidate"; break; fi
done
if [[ -n "$MPV_LICENSE_SRC" ]]; then
  copy_license "$MPV_LICENSE_SRC" "mpv-LICENSE"
fi
# The pinned mpv source in the Nix store carries the canonical LGPL/GPL texts.
if [[ -d "/nix/store" ]]; then
  for f in /nix/store/*-mpv-source-*/LICENSE.LGPL /nix/store/*-mpv-source-*/LICENSE.GPL; do
    if [[ -f "$f" ]]; then copy_license "$f" "mpv-$(basename "$f")"; fi
  done
  for f in /nix/store/*-libplacebo-*/LICENSE; do
    if [[ -f "$f" ]]; then copy_license "$f" "libplacebo-LICENSE"; fi
  done
fi
# License identifiers for the remaining bundled dependencies come from the
# Nix-resolved package metadata (the same pinned nixpkgs as the build).
LICENSE_EXPR="$(mktemp)"
cat > "$LICENSE_EXPR" <<'NIX'
let
  flake = builtins.getFlake (builtins.getEnv "MPV_FLAKE_DIR");
  nixpkgs = flake.inputs.nixpkgs;
  p = import nixpkgs { system = "aarch64-darwin"; };
  lib = flake.inputs.nixpkgs.lib;
  pkgLic = name:
    let
      l = p.${name}.meta.license or "unknown";
      names = xs: lib.concatStringsSep " OR "
        (map (x: if builtins.isAttrs x && (x ? licenses) then names x.licenses else (x.spdxId or x.shortName or (toString x))) xs);
    in
      if builtins.isList l then names l
      else if builtins.isAttrs l && (l ? licenses) then names l.licenses
      else if builtins.isAttrs l then names [ l ]
      else toString l;
  v = import (flake.outPath + "/nix/versions.nix");
in lib.concatStringsSep "\n" [
  "libmpv (mpv @ ${v.mpvCommit}) : LGPL-2.1-or-later (see mpv-LICENSE.LGPL)"
  "libplacebo ${p.libplacebo.version} : ${pkgLic "libplacebo"} (see libplacebo-LICENSE)"
  "FFmpeg ${p.ffmpeg.version} : ${pkgLic "ffmpeg"}"
  "libass ${p.libass.version} : ${pkgLic "libass"}"
  "FreeType ${p.freetype.version} : ${pkgLic "freetype"}"
  "HarfBuzz ${p.harfbuzz.version} : ${pkgLic "harfbuzz"}"
  "FriBidi ${p.fribidi.version} : ${pkgLic "fribidi"}"
  "libpng ${p.libpng.version} : ${pkgLic "libpng"}"
  "libxml2 ${p.libxml2.version} : ${pkgLic "libxml2"}"
  "mbedTLS ${p.mbedtls.version} : ${pkgLic "mbedtls"}"
  "dav1d ${p.dav1d.version} : ${pkgLic "dav1d"}"
  "uchardet ${p.libuchardet.version} : ${pkgLic "libuchardet"}"
  "shaderc ${p.shaderc.version} : ${pkgLic "shaderc"}"
  "glslang ${p.glslang.version} : ${pkgLic "glslang"}"
  "nixpkgs ${p.lib.trivial.release}"
]
NIX
if MPV_FLAKE_DIR="$FLAKE_DIR" "$NIX_BIN" "${NIX_FLAGS[@]}" eval --impure --raw --expr "$(cat "$LICENSE_EXPR")" > "$LICENSES_DIR/LICENSE-SUMMARY.txt" 2>/dev/null; then
  :
else
  rm -f "$LICENSES_DIR/LICENSE-SUMMARY.txt"
fi
rm -f "$LICENSE_EXPR"
if ! find "$LICENSES_DIR" -type f -name 'LICENSE*' -print 2>/dev/null | grep -q .; then
  echo "warning: no local license texts found" >&2
fi

# Write the manifest first so the loose manifest and the packaged archive carry
# identical, accurate provenance (never a stale pre-repack archive hash).
echo "== Writing manifest"
MANIFEST_OUT="$OUT_ROOT/$BUNDLE_NAME/manifest.json"
python3 "$SCRIPT_DIR/make-manifest.py" \
  --bundle-dir "$OUT_ROOT/$BUNDLE_NAME" \
  --versions-json "$("$NIX_BIN" "${NIX_FLAGS[@]}" build "path:$FLAKE_DIR#versions-json" --print-out-paths --no-link 2>/dev/null | tail -1)" \
  --versions-nix "$FLAKE_DIR/nix/versions.nix" \
  --min-os "$MIN_OS_VERSION" \
  --output "$MANIFEST_OUT"

echo "== Packing archive"
ARCHIVE_NAME="libmpv-xcframeworks_${BUNDLE_VERSION}_macos-arm64-gpu-next.tar.gz"
( cd "$OUT_ROOT" && tar -czf "$ARCHIVE_NAME" "$BUNDLE_NAME" )
ARCHIVE_SHA="$(cd "$OUT_ROOT" && shasum -a 256 "$ARCHIVE_NAME" | awk '{print $1}')"
printf '%s  %s\n' "$ARCHIVE_SHA" "$ARCHIVE_NAME" > "$OUT_ROOT/$ARCHIVE_NAME.sha256"
# Sidecar manifest records the finalized archive checksum without requiring
# the archive to hash itself. The loose bundle manifest stays free of it.
python3 "$SCRIPT_DIR/make-manifest.py" \
  --bundle-dir "$OUT_ROOT/$BUNDLE_NAME" \
  --versions-json "$("$NIX_BIN" "${NIX_FLAGS[@]}" build "path:$FLAKE_DIR#versions-json" --print-out-paths --no-link 2>/dev/null | tail -1)" \
  --versions-nix "$FLAKE_DIR/nix/versions.nix" \
  --min-os "$MIN_OS_VERSION" \
  --set-archive-sha256 "$ARCHIVE_NAME" "$ARCHIVE_SHA" \
  --output "$OUT_ROOT/${BUNDLE_NAME}.manifest.json"
# Repoint the "current" symlink to this version; prior version dirs/archives
# remain intact for rollback.
ln -sfn "$BUNDLE_NAME" "$OUT_ROOT/$BUNDLE_BASENAME-current"

echo "== Verifying"
"$SCRIPT_DIR/verify-macos-gpu-next.sh" "$OUT_ROOT/$BUNDLE_NAME"

echo
echo "Built: $OUT_ROOT/$BUNDLE_NAME"
echo "Manifest: $MANIFEST_OUT"

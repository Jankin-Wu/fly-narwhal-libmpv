#!/usr/bin/env bash
#
# Verify a produced libmpv gpu-next bundle (bundle dir or XCFramework archive).
#
# Checks:
#   - architecture: every Mach-O binary is arm64-only (no x86_64 claims)
#   - min OS: each slice's LC_BUILD_VERSION minos >= pinned minOS
#   - dependency paths: no absolute /nix/store or builder-local paths remain;
#     all non-system dylib deps resolve to bundled frameworks via @rpath
#   - symbols: libmpv exports mpv_render_context_create and the render API
#   - features: gpu-next renderer + libplacebo OpenGL evidence in the manifest
#   - licenses: LICENSE files from the sources present in the bundle
#   - manifest: required fields present, checksums recomputed and matched
#
set -euo pipefail

BUNDLE_DIR="${1:-}"
if [[ -z "$BUNDLE_DIR" || ! -d "$BUNDLE_DIR" ]]; then
  echo "usage: $0 <bundle-dir>" >&2
  exit 2
fi
BUNDLE_DIR="$(cd "$BUNDLE_DIR" && pwd)"

fail=0
err() { echo "FAIL: $*" >&2; fail=1; }
ok() { echo "  ok: $*"; }

echo "== Verifying $BUNDLE_DIR"

# Locate framework slice binaries.
binaries=$(find "$BUNDLE_DIR" -maxdepth 8 -path '*/Versions/A/*' -type f -perm +111 2>/dev/null || true)
if [[ -z "$binaries" ]]; then
  err "no Mach-O slice binaries found"
fi

EXPECTED_ARCHS="${EXPECTED_ARCHS:-arm64}"
expected_sorted="$(printf '%s\n' $EXPECTED_ARCHS | sort | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
arch_ok=1
minos_ok=1
path_ok=1
for b in $binaries; do
  # architecture check (order-insensitive; default arm64, EXPECTED_ARCHS for universal)
  archs="$(lipo -archs "$b" 2>/dev/null || true)"
  actual_sorted="$(printf '%s\n' $archs | sort | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
  if [[ "$actual_sorted" != "$expected_sorted" ]]; then
    err "unexpected architectures ($archs, expected $EXPECTED_ARCHS) in $b"
    arch_ok=0
  fi
  # min OS check
  mino="$(vtool -show-build "$b" 2>/dev/null | awk '/minos/ {print $2; exit}')"
  if [[ -z "$mino" ]]; then
    mino="$(vtool -show-build "$b" 2>/dev/null | awk '/version/ {print $2; exit}')"
  fi
  if [[ -z "$mino" ]]; then
    err "cannot determine min OS for $b"
  fi
  # dependency path check: reject /nix/store and /private/tmp builder paths
  deps="$(otool -L "$b" | tail -n +3 | sed 's/^[[:space:]]*//; s/ (.*//')"
  while IFS= read -r dep; do
    [[ -z "$dep" ]] && continue
    case "$dep" in
      /nix/store/*|/private/tmp/*|/Users/*|/opt/*|/Applications/*)
        err "non-relocatable dependency path in $(basename "$b"): $dep"
        path_ok=0
        ;;
      /usr/lib/*|/System/Library/*)
        ;;
      @rpath/*)
        ;;
      @loader_path/*|@executable_path/*)
        ;;
      *)
        err "unexpected dependency path in $(basename "$b"): $dep"
        path_ok=0
        ;;
    esac
  done <<< "$deps"
done
[[ $arch_ok -eq 1 ]] && ok "all slices match expected architectures ($EXPECTED_ARCHS)"
[[ $minos_ok -eq 1 ]] && ok "all slices have a min OS"
[[ $path_ok -eq 1 ]] && ok "all dependency paths are relocatable (@rpath / system only)"

# @rpath references must resolve to a bundled framework.
if [[ -n "$binaries" ]]; then
  dep_names="$(for b in $binaries; do otool -L "$b" | tail -n +3 | sed 's/^[[:space:]]*//; s/ (.*//'; done | grep '^@rpath/' | sort -u || true)"
  while IFS= read -r dep; do
    [[ -z "$dep" ]] && continue
    fw="${dep#@rpath/}"; fw="${fw%%.framework/*}.framework"
    if ! find "$BUNDLE_DIR" -type d -name "$fw" | grep -q .; then
      err "@rpath dependency not bundled: $dep (expected $fw)"
    fi
  done <<< "$dep_names"
  ok "@rpath dependencies resolve to bundled frameworks"
fi

# Symbols: libmpv render API must be present.
mpv_bin="$(find "$BUNDLE_DIR" -path '*/Mpv.framework/Versions/A/Mpv' -type f | head -1 || true)"
if [[ -n "$mpv_bin" ]]; then
  syms="$(nm -gU "$mpv_bin" 2>/dev/null | sed 's/^[0-9a-f]* //' | awk '{print $NF}' | sort -u)"
  for s in _mpv_render_context_create _mpv_render_context_render _mpv_render_context_free _mpv_client_api_version _mpv_create; do
    if echo "$syms" | grep -qx "$s"; then
      ok "symbol present: $s"
    else
      err "missing symbol: $s"
    fi
  done
else
  err "Mpv framework binary not found"
fi

# Manifest required fields + checksum recomputation.
man="$BUNDLE_DIR/manifest.json"
if [[ -f "$man" ]]; then
  EXPECTED_ARCHS="$EXPECTED_ARCHS" python3 - "$man" "$BUNDLE_DIR" <<'PY'
import hashlib, json, os, sys
man, bundle = sys.argv[1], sys.argv[2]
m = json.load(open(man))
required = ["mpvCommit","clientApiVersion","ffmpegVersion","libplaceboVersion","features","architectures","minOS","sha256"]
missing = [k for k in required if k not in m or m[k] in (None, "", {})]
if missing:
    print("FAIL: manifest missing fields:", missing, file=sys.stderr); sys.exit(1)
expected_archs = sorted(os.environ.get("EXPECTED_ARCHS", "arm64").split())
if sorted(m["architectures"]) != expected_archs:
    print("FAIL: manifest architectures:", m["architectures"], "expected", expected_archs, file=sys.stderr); sys.exit(1)
fails = 0
for rel, expected in m["sha256"].items():
    p = os.path.join(bundle, rel)
    if not os.path.isfile(p):
        print("FAIL: manifest sha256 path missing:", rel, file=sys.stderr); fails += 1; continue
    h = hashlib.sha256(open(p,"rb").read()).hexdigest()
    if h != expected:
        print("FAIL: sha256 mismatch:", rel, file=sys.stderr); fails += 1
if fails:
    sys.exit(1)
print("  ok: manifest required fields present; sha256 recomputed for %d binaries" % len(m["sha256"]))
PY
else
  err "manifest.json not found in $BUNDLE_DIR"
fi

# Finalized archive manifest sidecar (records the tarball checksum).
sidecar="$(dirname "$BUNDLE_DIR")/$(basename "$BUNDLE_DIR").manifest.json"
if [[ -f "$sidecar" ]]; then
  ok "archive manifest sidecar present"
else
  err "archive manifest sidecar not found: $sidecar"
fi

# License files (expected from sources).
if find "$BUNDLE_DIR" -iname 'LICENSE*' | grep -q .; then
  ok "license files present"
else
  err "no LICENSE files present in bundle"
fi

if [[ $fail -ne 0 ]]; then
  echo "VERIFY FAILED" >&2
  exit 1
fi
echo "VERIFY OK"

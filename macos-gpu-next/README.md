# macOS arm64 libmpv with libplacebo OpenGL (gpu-next) build pipeline

This directory produces the macOS arm64 XCFramework bundle needed by
FlyNarwhal's native-composition work (see
`fly-narwhal-flutter/design/native-composition-implementation.md` §3). It
builds **libmpv** (mpv pinned at the commit containing PR #18845, so
`MPV_RENDER_PARAM_RENDERER` + `gpu-next` are available) against **libplacebo
7.387.0** with its OpenGL backend, plus the matching headers, module map and
non-system dependency frameworks in an XCFramework bundle with a manifest.

Only **arm64** is built here. x86_64 is intentionally deferred.

## Requirements

- Apple Silicon macOS host with full Xcode at `/Applications/Xcode.app`
  (used for `xcodebuild -create-xcframework`, `install_name_tool`, `otool`,
  `vtool`, `plutil`, `lipo`).
- Nix (the daemon install) at `/nix/var/nix/profiles/default/bin/nix`.
- Network access to the pinned sources (GitHub mpv archive, TUNA nixpkgs
  snapshot) and the TUNA / cache.nixos.org binary caches.

## Quick start

```sh
# from the libmpv repo root
macos-gpu-next/scripts/build-macos-gpu-next.sh
```

This:

1. `nix build path:./macos-gpu-next#libs` — builds arm64 `libmpv` +
   `libplacebo` + dependencies from pinned inputs.
2. Rewrites `@rpath` ids and assembles `.framework` / `.xcframework` bundles
   with the host Xcode tools (`scripts/build_xcframeworks.py`).
3. Writes `manifest.json` from the real artifacts (`scripts/make-manifest.py`).
4. Packs a version-isolated archive and verifies it
   (`scripts/verify-macos-gpu-next.sh`).

Outputs go to `macos-gpu-next/out/`:

```
out/
  libmpv-xcframeworks_0.8.0-gpu-next/            # bundle (frameworks + xcframeworks + manifest.json)
  libmpv-xcframeworks_0.8.0-gpu-next/...tar.gz      # packed archive
  libmpv-xcframeworks_0.8.0-gpu-next/...tar.gz.sha256
  libmpv-xcframeworks-current -> libmpv-xcframeworks_0.8.0-gpu-next
```

### Overrides

| Variable | Purpose |
|---|---|
| `MPV_XCFRAMEWORK_VERSION` | Override the bundle version (default from `nix/versions.nix`) |
| `OUT_DIR` | Override output root (default `macos-gpu-next/out`) |
| `NIX_BIN` | Path to `nix` |
| `SKIP_NIX_PREFETCH=1` | Skip the TUNA mirror prefetch helper step |

## Pinned versions (`nix/versions.nix`)

| Input | Value / reason |
|---|---|
| mpv | `37d7b139af0a00027b46b2435fa7d108014c820f` — PR #18845 merged 2026-11-22, `MPV_CLIENT_API_VERSION` 2.7. Not a release: v0.42.0 (2026-11-05) predates the change. |
| libplacebo | `7.387.0` — the exact minimum mpv `meson.build` requires (`version: '>=7.387.0'`); built with `-Dopengl=true -Dshaderc=true`. |
| nixpkgs | TUNA nixpkgs-unstable channel snapshot (`flake.lock` pins the tarball narHash); supplies FFmpeg 9.1, libass 0.17.5, FreeType 2.15.0, HarfBuzz 14.5.1, FriBidi 1.0.18, libpng 1.6.59, libxml2 2.15.4, mbedTLS 3.6.8, dav1d 1.5.3, uchardet 0.0.8, shaderc 2026.1, glslang 16.6.0, vulkan-loader 1.4.363.0, lcms2 2.19.1, libdovi 3.4.0, libiconv 115.100.1. |
| upstream framework | media-kit/libmpv-darwin-build @ `975ffccd` (vendored under `upstream/`, see `docs/upstream-framework.md`) |

FFmpeg minimum check: mpv's `meson.build` requires libavcodec ≥ 60.16 →
FFmpeg 6.0+; the pinned nixpkgs supplies FFmpeg 9.1 (recorded into the
manifest from the resolved version).

Exact resolved dependency versions are written to `manifest.json` after a
build, and the manifest's `sha256` map is computed from the actual binaries.

## Manifest fields (`manifest.json`)

`mpvCommit`, `clientApiVersion`, `ffmpegVersion`, `libplaceboVersion`,
`features` (gpuNext, libplaceboOpenGL, openglRenderAPI, videToolbox,
rendererParam), `architectures`, `minOS`, `sha256` (per binary), plus
provenance (`dependencies`, `frameworks` with install names + deps, `archive`
with the tar.gz checksum).

## Version isolation, clean builds, rollback

- Outputs are keyed by version: `out/libmpv-xcframeworks_<version>/` and
  `libmpv-xcframeworks_<version>_macos-arm64-gpu-next.tar.gz`. Old versions
  are never deleted by a new build; `libmpv-xcframeworks-current` is repointed
  only after a successful verify.
- **Rollback:** point the consumer at an older `out/libmpv-xcframeworks_<old>/`
  (or older `.tar.gz`), or retarget the `-current` symlink back to the old
  version. The existing packaged `v0.7.2` archive stays the fallback.
- **Clean build:**
  ```sh
  rm -rf macos-gpu-next/out
  nix store gc   # optional: drop previous build outputs
  macos-gpu-next/scripts/build-macos-gpu-next.sh
  ```
  `nix build` itself is content-addressed: a clean build produces the same
  store derivation for the same pins.

## Using an offline / mirror-only nixpkgs

If `mirrors.tuna.tsinghua.edu.cn` is unreachable, override the input with a
local nixpkgs checkout:

```sh
nix --extra-experimental-features 'nix-command flakes' build \
  path:./macos-gpu-next#libs \
  --override-input nixpkgs path:/path/to/nixpkgs
```

## Verification only

```sh
macos-gpu-next/scripts/verify-macos-gpu-next.sh macos-gpu-next/out/libmpv-xcframeworks-current
```

# Upstream framework provenance

`macos-gpu-next/upstream/` is a vendored copy of the Nix framework from
[media-kit/libmpv-darwin-build](https://github.com/media-kit/libmpv-darwin-build).

| Property | Value |
|---|---|
| Upstream repo | `https://github.com/media-kit/libmpv-darwin-build` |
| Pinned revision | `975ffccdb1ee31303f2e3d29b96d7c9a19e697ec` (HEAD at time of vendoring) |
| nixpkgs flake hash | `sha256-nkVn0QGAlahpgCw5ZEW16QovGOc5b8UiZlSnnp5V+e8=` |
| License | MIT (see `upstream/LICENSE.txt`) |

## What was copied

```
upstream/
  nix/            Nix derivations, utils, cross-files
  patches/        upstream patches (mpv-fix-missing-objc, audiounit, ffmpeg, ...)
  cross-files/    meson cross files
  packages.lock.nix
  flake.nix / flake.lock / Makefile / .nix / .envrc
```

These files are kept unmodified as a reference / starting point. The active
pipeline in `macos-gpu-next/flake.nix` and `nix/*.nix` adapts them rather
than invoking upstream's flake directly, because:

1. **nixpkgs pin is too old for libplacebo 7.387.0.** Upstream's `flake.lock`
   pins nixpkgs from 2024-12 (nixpkgs 24.11 era), whose libplacebo predates
   the `>=7.387.0` that mpv now requires. The new flake pins a current
   nixpkgs snapshot (TUNA channel) that ships libplacebo 7.387.0.
2. **mpv version.** Upstream builds mpv `v0.36.0`; the new pipeline builds
   the pinned commit `37d7b139af` (PR #18845) from source.
3. **libplacebo/OpenGL is enabled.** Upstream's `mk-pkg-mpv` explicitly
   disables libplacebo/OpenGL (`-Dlibplacebo=disabled`, `-Dgl=disabled`,
   `-Dplain-gl=disabled`). The new `nix/mpv.nix` enables `libplacebo`,
   `gl`, `plain-gl`, `gl-cocoa`, `videotoolbox-gl` and keeps `cocoa` (for
   CoreAudio); it leaves the libmpv render API as the drawing surface (no
   cocoa-cb window).
4. **Toolchain.** Upstream depends on a host `Xcode.app` path (`.nix/config/xcode.path`)
   wired into its cross files and its own `xcodebuild`-swift wrapper
   derivations. The new pipeline uses the nixpkgs darwin stdenv for the
   compile, and uses host Xcode tools only in the host-side bundling step
   (`scripts/build_xcframeworks.py`), outside the Nix sandbox.
5. **arm64 only.** Upstream builds iOS + macOS and universal archives; this
   pipeline is restricted to `aarch64-darwin`.

## Patch rationale

The new `nix/mpv.nix` applies `upstream/patches/mpv-fix-missing-objc.patch`
only. It still applies cleanly at the pinned commit: the `cocoa` block in
`meson.build` does not call `add_languages('objc')`, so building with
`-Dcocoa=enabled -Dcplus=false` needs that patch. The other upstream patches
are not required for this macOS libmpv-only build:

- `mpv-audiounit-shared-session.patch` (iOS AudioUnit session sharing) —
  partially fails to apply at this commit and is irrelevant to macOS
  (audiounit is disabled, coreaudio enabled).
- `mpv-remove-libass.patch` — audio variant only (not used).

If you need a patch to apply here, keep it general (no project names) and
record it in this section.

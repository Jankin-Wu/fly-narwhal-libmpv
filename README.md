# fly-narwhal-libmpv

Self-hosted libmpv archive mirror for [FlyNarwhal](https://github.com/FNOSP/FlyNarwhal) Windows desktop builds.

## Purpose

Upstream daily builds (zhongfly/mpv-winbuild, shinchiro/mpv-winbuild-cmake) only keep the last ~30 days of releases. To avoid build failures caused by deleted assets, this repository hosts the exact libmpv archives that FlyNarwhal pins.

## How FlyNarwhal fetches the archives

The Flutter/CMake build downloads the **latest release** from this repository:

- x86_64: `https://github.com/Jankin-Wu/fly-narwhal-libmpv/releases/latest/download/mpv-dev-x86_64.7z`
- aarch64: `https://github.com/Jankin-Wu/fly-narwhal-libmpv/releases/latest/download/mpv-dev-aarch64.7z`

The matching SHA256 checksums are stored in [`mpv-sha256.txt`](./mpv-sha256.txt) in the repository root. The build script downloads this file first and verifies the archive against it.

## Current status

- Repository created and populated with x86_64 + aarch64 archives.
- Tag `v2026.05.31` pushed and release auto-published via GitHub Actions.
- Release assets are available at `https://github.com/Jankin-Wu/fly-narwhal-libmpv/releases/latest/download/...`

## How releases are published

The repository includes a GitHub Actions workflow (`.github/workflows/release.yml`) that automatically creates a release and uploads the archives whenever a tag matching `v*` is pushed.

To publish a new version:

1. Replace `mpv-dev-x86_64.7z` and/or `mpv-dev-aarch64.7z` with the new archives.
2. Update `mpv-sha256.txt` with the new SHA256 values.
3. Commit and push the changes.
4. Push a new tag matching `v*` (for example: `git tag v2026.06.01 && git push origin v2026.06.01`).
5. GitHub Actions will create the release and upload the assets automatically.

## Current archives

| Architecture | Source archive | Commit | SHA256 |
|---|---|---|---|
| x86_64  | shinchiro/mpv-winbuild-cmake `20260531` | `13a3e3a` | `3e963f0c8dfd7273470e65fbe34b47dd745bcfaf21cb20ced4ed6a502f392a7b` |
| aarch64 | shinchiro/mpv-winbuild-cmake `20260531` | `13a3e3a` | `64ad76064c4ca26377334746f2897570cea9ad0426a8782d130b2f0485f68fdd` |

> Note: The originally intended `mpv-dev-x86_64-20260706-git-c8c7d91a8e` (zhongfly build) could not be located online because zhongfly only retains releases for ~30 days. The 2026-05-31 shinchiro build is used as the initial version while keeping the same archive layout and is verified to work with FlyNarwhal's full libmpv setup.

## macOS arm64 libmpv (libplacebo OpenGL / gpu-next) pipeline

A separate, version-pinned pipeline for building a macOS **arm64** libmpv
with libplacebo OpenGL (gpu-next render API, mpv commit containing PR #18845)
lives in [`macos-gpu-next/`](./macos-gpu-next). It is independent from the
Windows archives above; see
[`macos-gpu-next/README.md`](./macos-gpu-next/README.md) for commands, pins,
manifest fields and rollback/clean-build notes.

```sh
macos-gpu-next/scripts/build-macos-gpu-next.sh
```

## Unified desktop native HDR release

`Publish unified libmpv gpu-next` (`.github/workflows/unified-libmpv-release.yml`)
builds **one release** for Windows x64/ARM64, macOS arm64/x86_64, and Linux
x64/ARM64 from the pinned mpv source and patch digests in
[`u-libmpv/source.json`](./u-libmpv/source.json). The release tag is
`libmpv-v0.42.0-324-g0cc359ce9b`; pushing that tag (or manually dispatching
the workflow with the same `release_tag`) starts the build.

- Windows compiles patched mpv and libplacebo in the matching FFmpeg-Builds
  toolchain image; Linux builds both from source on Ubuntu 24.04; macOS builds
  patched mpv and libplacebo through Nix on both slices and merges the
  XCFrameworks.
- The release job validates every archive, manifest, SHA256 sidecar, and
  source build record before creating the GitHub Release. It refuses to
  replace existing assets and never changes the legacy `latest` release.
- The client pins this tag for **all three desktops** in
  `scripts/libmpv/libmpv.lock.json`. The per-platform manifests expose the same
  mpv commit, source archive digest, libplacebo version, and patch digests.
- The older macOS and Windows packaging workflows are legacy paths for
  historical releases; the unified workflow does not promote their outputs.

For a later upstream bump, update the pinned sources, patch copies and
digests, then produce a new release tag. Do not replace assets on an existing
release.

## Windows gpu-next libmpv packaging (CI)

The `Package Windows libmpv gpu-next` workflow
(`.github/workflows/windows-libmpv-package.yml`) produces pinned **x64** and
**arm64** libmpv packages built on libplacebo + gpu-next + D3D11
(Client API 2.8). Trigger it via `workflow_dispatch` (or push a tag matching
`libmpv-gpunext-windows-*`); when `publish_release` is enabled it uploads to a
GitHub Release using that fixed tag with `--latest=false` so the legacy
`/releases/latest/download/...` links above keep resolving to the `v*` mirror
release.

- Upstream pin: `windows-gpu-next/upstream-lock.json` records the upstream repo
  (`zhongfly/mpv-winbuild`), tag, asset names, archive SHA-256 values, mpv commit
  and minimum Client API version. Update these together when bumping.
- Verification (`windows-gpu-next/scripts/package_windows.py`):
  - Verifies upstream archive SHA-256, extracts, and checks all public headers
    (`client.h`, `render.h`, `render_gl.h`, `stream_cb.h`), `libmpv.dll.a` and
    `libmpv-2.dll` are present.
  - Parses `MPV_CLIENT_API_VERSION` from `client.h` and checks it meets
    `minClientApiVersion`.
  - Parses the PE header and export table to confirm CPU machine type
    (`0x8664` x64 / `0xaa64` arm64), required `mpv_*` exports, and mpv version
    string / commit match.
  - On x64 CI, loads `libmpv-2.dll` at runtime to verify `mpv_client_api_version()`
    and `mpv_create()`/`mpv_destroy()`.
  - Repackages into `libmpv-gpu-next-windows-<arch>-<version>.7z` containing
    `include/mpv/*.h`, `libmpv.dll.a`, `libmpv-2.dll` and `manifest.json` at the
    archive root, alongside `<archive>.sha256` and `<archive>.manifest.json`
    sidecars.
  - Re-extracts the produced `.7z` with both `7z` and `cmake -E tar` and checks
    every hash recorded in `manifest.json`.
- Publishing refuses to overwrite assets already present on the release tag, so
  tags referenced by client lock files stay immutable.

Example published assets for tag `libmpv-gpunext-windows-0.1.0`:
- `libmpv-gpu-next-windows-x64-0.1.0.7z` (+ `.sha256`, `.manifest.json`)
- `libmpv-gpu-next-windows-arm64-0.1.0.7z` (+ `.sha256`, `.manifest.json`)

FlyNarwhal's Windows native composition builds download the exact pinned
`tag` / `asset` / `archiveSha256` from `scripts/libmpv/libmpv.lock.json` and also
verify the bundled `libmpv-2.dll` against `dllSha256`.


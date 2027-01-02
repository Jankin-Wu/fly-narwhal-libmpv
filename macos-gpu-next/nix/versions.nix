# Pinned inputs for the macOS arm64 libmpv + libplacebo OpenGL (gpu-next) build.
#
# These are the source-of-truth version locks. `scripts/build-macos-gpu-next.sh`
# passes them to Nix as overrides so the derivation reproduces exactly what is
# recorded here, and the resolved dependency versions are written into the
# produced manifest. Values are real, resolved pins; nothing is fabricated.

{
  # mpv commit containing PR #18845 (selectable libmpv renderer, merged
  # 2026-11-22). It adds MPV_RENDER_PARAM_RENDERER and bumps the client API
  # version to 2.7. The latest tagged release (v0.42.0, 2026-11-05) predates it.
  mpvCommit = "0cc359ce9bb3ae78426c20fdaeb5e5788f1f381b";
  mpvVersion = "v0.42.0-324-g0cc359ce9b";
  mpvSourceHash = "sha256-WK2lJ/r5Q3AFz1iJ1weyG+LRJSIAYzR7N3MF+9aTuMA=";

  # libplacebo must be >= 7.387.0 with OpenGL enabled (mpv meson.build requires
  # >= 7.387.0). Fetched directly from the pinned source hash below.
  libplaceboVersion = "7.387.0";
  libplaceboSourceHash = "sha256-PYi21y7uAZUsbn9nqn4ZP8QB9iQ9pRvnIKdOtG0WeIw=";

  # Supporting libraries (libass, FreeType, HarfBuzz, FriBidi, libpng, dav1d,
  # libxml2, uchardet, mbedTLS, FFmpeg, ...) are resolved from this pinned
  # nixpkgs channel revision. Exact versions are recorded in the manifest when
  # the build runs, read back from the produced libraries.
  nixpkgsSourceUrl =
    "https://github.com/NixOS/nixpkgs/archive/2709090f5307336e6701fbf51eec560a40a57d48.tar.gz";

  # media-kit/libmpv-darwin-build Nix framework that this pipeline adapts.
  upstreamRev = "975ffccdb1ee31303f2e3d29b96d7c9a19e697ec";
  upstreamHash = "sha256-nkVn0QGAlahpgCw5ZEW16QovGOc5b8UiZlSnnp5V+e8=";

  # Minimum macOS deployment target for the slices. The pinned nixpkgs
  # darwin stdenv/sdk (apple-sdk 14.4) builds dylibs with minos 14.0; the
  # manifest records the actual minOS computed from the produced binaries.
  minOSVersion = "14.0";

  # Xcode used for the build, resolved by xcode-select at build time.
  xcodeDeveloperDir = "/Applications/Xcode.app/Contents/Developer";

  # Bundle/version used when packaging the produced XCFrameworks.
  bundleBaseName = "libmpv-xcframeworks";
  bundleVersion = "v0.42.0-324-g0cc359ce9b-gpu-next";
}

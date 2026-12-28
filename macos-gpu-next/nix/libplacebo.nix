# libplacebo with OpenGL enabled for macOS arm64.
#
# The flake's pinned nixpkgs snapshot ships libplacebo 7.387.0, which is the
# exact minimum mpv requires at the pinned commit ("dependency('libplacebo',
# version: '>=7.387.0')"). The derivation is re-evaluated here so that:
#   - the version is asserted against versions.libplaceboVersion, and
#   - OpenGL support is explicitly enabled in the Meson options (the default
#     is 'auto', which resolves to enabled on Darwin; enabling it explicitly
#     makes the build fail loudly if the OpenGL backend were ever dropped).
{
  pkgs,
  lib,
  versions,
}:

let
  base = pkgs.libplacebo;
  versionOk = base.version == versions.libplaceboVersion;
in
if !versionOk then
  throw "libplacebo version mismatch: nixpkgs provides ${base.version}, versions.libplaceboVersion is ${versions.libplaceboVersion}"
else
  base.overrideAttrs (oldAttrs: {
    patches = (oldAttrs.patches or [ ]) ++ [
      ../patches/libplacebo-macos-rect-texturesize.patch
    ];
    mesonFlags = oldAttrs.mesonFlags ++ [
      (lib.mesonEnable "opengl" true)
      (lib.mesonEnable "shaderc" true)
    ];
  })

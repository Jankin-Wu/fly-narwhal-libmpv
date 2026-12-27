# Supporting libraries for the macOS arm64 libmpv build (nixpkgs pins).
#
# These are resolved from the pinned nixpkgs snapshot in flake.nix. Exact
# resolved versions are harvested from the built outputs at manifest time
# (they are not repeated here, to avoid drifting from what is actually built).
{
  pkgs,
  lib,
  versions,
}:

let
  # libplacebo is re-evaluated in nix/libplacebo.nix (OpenGL explicitly on).
  # All other libraries come straight from the pinned nixpkgs.
in
{
  ffmpeg = pkgs.ffmpeg;
  libass = pkgs.libass;
  freetype = pkgs.freetype;
  harfbuzz = pkgs.harfbuzz;
  fribidi = pkgs.fribidi;
  libpng = pkgs.libpng;
  libxml2 = pkgs.libxml2;
  mbedtls = pkgs.mbedtls;
  dav1d = pkgs.dav1d;
  libuchardet = pkgs.libuchardet;
  # libplacebo (OpenGL) transitive dependencies.
  shaderc = pkgs.shaderc;
  glslang = pkgs.glslang;
  vulkan-loader = pkgs.vulkan-loader;
  lcms2 = pkgs.lcms2;
  libdovi = pkgs.libdovi;
  libiconv = pkgs.libiconv;

  # Everything whose dylibs must be bundled into the XCFramework bundle.
  # Explicitly select the `out` output: for some packages (ffmpeg, glslang,
  # lcms2, libxml2, uchardet) nixpkgs' default output is `bin`, which has no
  # lib/ dir; the dylibs live in `out` (ffmpeg: `lib` handled separately).
  all =
    with pkgs;
    [
      libass.out
      freetype.out
      harfbuzz.out
      fribidi.out
      libpng.out
      libxml2.out
      mbedtls.out
      dav1d.out
      libuchardet.out
      # libplacebo (OpenGL) links these non-system libraries.
      shaderc.lib
      glslang.out
      vulkan-loader.out
      lcms2.out
      libdovi.out
      libiconv.out
    ];

  # ffmpeg shared libs (avcodec, avformat, avutil, swscale, swresample, ...).
  ffmpegLibs = [ pkgs.ffmpeg.lib ];
}

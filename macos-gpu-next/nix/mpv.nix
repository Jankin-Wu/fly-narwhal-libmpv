# libmpv + libplacebo shared-source macOS slice (arm64 or x86_64).
#
# The source pin is checked in versions.nix. Canonical u-libmpv patches are
# mirrored into the flake tree for pure evaluation. We keep libmpv enabled,
# disable the Cocoa player, and apply the shared source patches on every build.
{
  pkgs,
  lib,
  mpvSource,
  versions,
  mpvPatches,
  libplaceboPatch,
}:

let
  patchedSource = pkgs.runCommand "mpv-source-${versions.mpvCommit}" { nativeBuildInputs = [ pkgs.patch pkgs.python3 ]; } ''
    mkdir -p $out
    cp -r ${mpvSource}/. $out/
    chmod -R u+w $out
    cd $out
    for patch_file in ${mpvPatches}/mpv-*.patch; do
      patch --batch --forward --fuzz=0 -p1 < "$patch_file"
    done
    python3 - "$out/common/version.h.in" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
s = p.read_text()
assert s.count('"@VERSION@"') == 1
p.write_text(s.replace('"@VERSION@"', '"${versions.mpvVersion}"'))
PY
    chmod -R u+w $out
    # let the downstream meson build copy the tree into a writable work dir
    chmod -R a+rX $out
  '';

  # Minimal macOS-targeted option set. Mirrors upstream's macOS options minus
  # anything that needs Swift/cocoa-cb (not used: we drive rendering through
  # the libmpv render API). cocoa is kept enabled for the CoreAudio/Cocoa
  # bridge mpv expects on macOS; cplayer=false so the Swift requirement is
  # not enforced (same reasoning as upstream).
  mpvOptions = [
    # --- core -----------------------------------------------------------
    "-Dlibmpv=true"
    "-Dcplayer=false"
    "-Dgpl=false"
    "-Dtests=false"
    "-Dbuild-date=false"
    "-Dmanpage-build=disabled"
    "-Dhtml-build=disabled"
    "-Dpdf-build=disabled"

    # --- misc: keep what the existing media_kit macOS full build keeps ---
    "-Diconv=enabled"
    "-Duchardet=enabled"
    "-Dzlib=enabled"
    "-Dlibarchive=disabled"
    "-Dlua=disabled"
    "-Djavascript=disabled"
    "-Dlcms2=disabled"
    "-Dlibbluray=disabled"
    "-Ddvdnav=disabled"
    "-Dcdda=disabled"
    "-Ddvbin=disabled"
    "-Dzimg=disabled"
    "-Drubberband=disabled"
    "-Dsdl2-video=disabled"
    "-Dsdl2-audio=disabled"
    "-Dcplugins=disabled"
    "-Dvector=disabled"

    # --- libplacebo / GPU rendering (the new part) ----------------------
    # Note: at the pinned commit libplacebo is an unconditional dependency
    # (no -Dlibplacebo option); the gpu-next render backend is always built.
    "-Dshaderc=disabled"     # use libplacebo's own shaderc-backed GLSL compiler
    "-Dspirv-cross=disabled"
    "-Dgl=enabled"
    "-Dplain-gl=enabled"
    "-Dgl-cocoa=enabled"
    "-Dvideotoolbox-gl=enabled"
    "-Dvulkan=disabled"      # OpenGL-only path; libplacebo OpenGL backend

    # --- other VOs / backends disabled (same as upstream) ----------------
    "-Degl=disabled"
    "-Degl-android=disabled"
    "-Degl-angle=disabled"
    "-Degl-angle-lib=disabled"
    "-Degl-angle-win32=disabled"
    "-Degl-drm=disabled"
    "-Degl-wayland=disabled"
    "-Degl-x11=disabled"
    "-Dgbm=disabled"
    "-Dgl-dxinterop=disabled"
    "-Dgl-win32=disabled"
    "-Dgl-x11=disabled"
    "-Dcaca=disabled"
    "-Dd3d11=disabled"
    "-Ddirect3d=disabled"
    "-Ddrm=disabled"
    "-Djpeg=disabled"
    "-Dsdl2-video=disabled"
    "-Dsixel=disabled"
    "-Dvdpau=disabled"
    "-Dvdpau-gl-x11=disabled"
    "-Dvaapi=disabled"
    "-Dvaapi-drm=disabled"
    "-Dvaapi-wayland=disabled"
    "-Dvaapi-x11=disabled"
    "-Dwayland=disabled"
    "-Dx11=disabled"
    "-Dxv=disabled"

    # --- hwaccel -----------------------------------------------------------
    "-Dvideotoolbox-pl=enabled"
    "-Dandroid-media-ndk=disabled"
    "-Dcuda-hwaccel=disabled"
    "-Dcuda-interop=disabled"
    "-Dd3d-hwaccel=disabled"
    "-Dd3d9-hwaccel=disabled"
    "-Dgl-dxinterop-d3d9=disabled"
    "-Dios-gl=disabled"

    # --- audio -------------------------------------------------------------
    "-Dcoreaudio=enabled"
    "-Daudiounit=disabled"
    "-Dalsa=disabled"
    "-Djack=disabled"
    "-Dopenal=disabled"
    "-Dopensles=disabled"
    "-Doss-audio=disabled"
    "-Dpipewire=disabled"
    "-Dpulse=disabled"
    "-Dsdl2-audio=disabled"
    "-Dsndio=disabled"
    "-Dwasapi=disabled"

    # --- macOS specific ------------------------------------------------------
    "-Dcocoa=disabled"
    "-Dmacos-cocoa-cb=disabled"
    "-Dmacos-media-player=disabled"
    "-Dmacos-touchbar=disabled"
    # Swift-disabled: cocoa still compiles player/clipboard/clipboard-mac.m,
    # which needs the Swift bridge (swift.h) generated only with Swift. The
    # mpv-clipboard-mac-no-swift.patch adds an Objective-C NSPasteboard
    # fallback (used when HAVE_SWIFT is 0) so no host Swift toolchain is
    # needed and the build stays self-contained/sandboxable.
    "-Dswift-build=disabled"
  ];
in
pkgs.stdenv.mkDerivation {
  pname = "libmpv-gpu-next";
  version = "mpv-${builtins.substring 0 10 versions.mpvCommit}";

  src = patchedSource;
  dontUnpack = true;

  nativeBuildInputs = [
    pkgs.meson
    pkgs.ninja
    pkgs.pkg-config
    pkgs.python3
  ];

  buildInputs = [
    (import ./libplacebo.nix { inherit pkgs lib versions libplaceboPatch; })
    pkgs.ffmpeg
    pkgs.libass
    pkgs.libuchardet
    pkgs.zlib
    pkgs.libiconv
  ];

  configurePhase = ''
    runHook preConfigure
    meson setup build $src \
      --prefix=$out \
      --libdir=lib \
      --buildtype=release \
      --default-library=shared \
      -Db_ndebug=if-release \
      -Dc_args="-mmacosx-version-min=${versions.minOSVersion}" \
      -Dc_link_args="-mmacosx-version-min=${versions.minOSVersion}" \
      ${lib.concatMapStringsSep " " (o: o) mpvOptions}
    runHook postConfigure
  '';

  buildPhase = ''
    runHook preBuild
    ninja -C build -j$NIX_BUILD_CORES
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib $out/include/mpv
    cp build/libmpv*.dylib $out/lib/ 2>/dev/null || \
      find build -maxdepth 1 -name 'libmpv*.dylib' -exec cp {} $out/lib/ \;
    cp $src/include/mpv/*.h $out/include/mpv/
    runHook postInstall
  '';

  meta = with lib; {
    description = "libmpv built with libplacebo OpenGL (gpu-next render API) for macOS arm64";
    license = licenses.lgpl2Plus;
    platforms = [ "aarch64-darwin" "x86_64-darwin" ];
  };
}

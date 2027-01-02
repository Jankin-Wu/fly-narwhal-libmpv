# libplacebo with OpenGL enabled for macOS (arm64 and x86_64).
#
# nixpkgs-26.05-darwin is the last branch whose stdenv/cache supports
# x86_64-darwin; it ships libplacebo 7.360.1, whereas mpv at our pinned
# commit requires >= 7.387.0. So we keep nixpkgs' libplacebo derivation
# (identical build inputs / flags to upstream's 7.387.0 package.nix) and
# pin version + source tarball hash from versions.nix. OpenGL and shaderc
# are explicitly enabled for the gpu-next render API.
{
  pkgs,
  lib,
  versions,
  libplaceboPatch,
}:

pkgs.libplacebo.overrideAttrs (oldAttrs: {
  version = versions.libplaceboVersion;
  src = pkgs.fetchFromGitLab {
    domain = "code.videolan.org";
    owner = "videolan";
    repo = "libplacebo";
    tag = "v${versions.libplaceboVersion}";
    hash = versions.libplaceboSourceHash;
  };
  patches = (oldAttrs.patches or [ ]) ++ [
    libplaceboPatch
  ];
  mesonFlags = oldAttrs.mesonFlags ++ [
    (lib.mesonEnable "opengl" true)
    (lib.mesonEnable "shaderc" true)
    (lib.mesonEnable "vulkan" false)
    (lib.mesonEnable "vk-proc-addr" false)
    (lib.mesonEnable "d3d11" false)
    (lib.mesonEnable "lcms" false)
  ];
})

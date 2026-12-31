# macOS arm64 libmpv + libplacebo OpenGL (gpu-next) build pipeline.
#
# Adapted from media-kit/libmpv-darwin-build @ 975ffccdb1ee (vendored under
# ./upstream, see ./docs/upstream-framework.md). Unlike upstream's nixpkgs
# pin (24.11 era, libplacebo < 7.387), this flake pins a current nixpkgs
# snapshot whose libplacebo is 7.387.0 (the exact minimum mpv requires).
# Only the aarch64-darwin slice is built here; x86_64 is deferred.
#
# Two stages:
#   1. Nix builds arm64 libmpv + dependency dylibs (`packages.libs`).
#   2. scripts/build-macos-gpu-next.sh (host Xcode tools, outside the Nix
#      sandbox) rewrites @rpath ids, assembles .framework/.xcframework
#      bundles, computes the manifest (versions + sha256 from the real
#      artifacts) and writes the version-isolated archive bundle.
#
# Inputs:
#   nixpkgs is pinned to an immutable GitHub commit (c6886d43, libplacebo 7.387.0).
#   Offline/mirror-limited: pass `--override-input nixpkgs path:/path/to/nixpkgs`.
{
  description = "macOS arm64 libmpv + libplacebo OpenGL (gpu-next) XCFramework bundle";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/c6886d43ba48ee635b6fdd0959ce725b4d72efd2";

  outputs =
    { self, nixpkgs }:
    let
      mkSystem = system:
      let
      pkgs = import nixpkgs {
        inherit system;
        config = {
          allowUnfree = false;
          allowUnsupportedSystem = true;
          # nixpkgs 26.11 hides x86_64-darwin behind this explicit opt-in;
          # we still build x86_64 natively on macos-15-intel from this tree.
          allowDeprecatedx86_64Darwin = "force";
        };
      };
      lib = pkgs.lib;
      versions = import ./nix/versions.nix;

      # mpv source is pinned by the recursive sha256 of the unpacked tree
      # (stable across archive downloads; mpvSourceHash in versions.nix).
      mpvSource = builtins.fetchTarball {
        url = "https://github.com/mpv-player/mpv/archive/${versions.mpvCommit}.tar.gz";
        sha256 = versions.mpvSourceHash;
      };

      libplacebo = import ./nix/libplacebo.nix { inherit pkgs lib versions; };
      deps = import ./nix/deps.nix { inherit pkgs lib versions; };

      mpv = import ./nix/mpv.nix {
        inherit pkgs lib mpvSource versions;
      };

      # Stage-1 output: every arm64 dylib that must be bundled, plus mpv headers.
      libs = pkgs.stdenvNoCC.mkDerivation {
        pname = "libmpv-gpu-next-libs";
        version = "mpv-${builtins.substring 0 10 versions.mpvCommit}";
        dontUnpack = true;
        nativeBuildInputs = [ pkgs.python3 ];
        buildPhase = ''
          mkdir -p $out/lib $out/include/mpv
          copy_first() {
            # Never overwrite a soname already bundled from a different
            # nixpkgs variant (libiconv.2.dylib has different exports in
            # Apple-style libiconv 115 vs GNU libiconv 1.19). First copy wins
            # in list order; host script rewrites deps to that bundled name.
            local src="$1" dst="$out/lib/$(basename "$1")"
            if [ ! -e "$dst" ]; then cp "$src" "$dst"; chmod 755 "$dst"; fi
          }
          # libmpv itself
          for f in $(find ${mpv}/lib -maxdepth 1 -name 'libmpv*.dylib' -type f); do copy_first "$f"; done
          # dependency dylibs, skipping subset/static artifacts
          for dep in ${libplacebo} ${lib.concatStringsSep " " deps.ffmpegLibs} ${lib.concatStringsSep " " deps.all}; do
            if [ -d "$dep/lib" ]; then
              for f in $(find "$dep/lib" -maxdepth 1 -type f -name '*.dylib' ! -name '*-subset.*.dylib'); do copy_first "$f"; done
            fi
          done
          # Two libiconv ABI variants exist in the pinned closure and share the
          # soname libiconv.2.dylib: Apple-compat libiconv 115 (exports
          # iconv/iconv_*) and GNU libiconv (exports libiconv_*).
          # Resolve their store dirs dynamically so this works on both
          # aarch64-darwin and x86_64-darwin without hardcoded store hashes.
          libiconv115_dir=""
          libiconv_gnu_dir=""
          for d in /nix/store/*-libiconv-*; do
            if [ -f "$d/lib/libiconv.2.dylib" ]; then
              case "$(basename "$d")" in
                *-libiconv-115*) libiconv115_dir="$d" ;;
                *) libiconv_gnu_dir="$d" ;;
              esac
            fi
          done
          if [ -z "$libiconv115_dir" ] || [ -z "$libiconv_gnu_dir" ]; then
            echo "error: failed to locate both libiconv variants in closure" >&2
            exit 1
          fi
          cp "$libiconv115_dir/lib/libiconv.2.dylib" $out/lib/libiconv115.2.dylib
          cp "$libiconv_gnu_dir/lib/libiconv.2.dylib" $out/lib/libgnuiconv.2.dylib
          cp "$libiconv115_dir/lib/libcharset.1.dylib" $out/lib/libcharset115.1.dylib
          cp "$libiconv_gnu_dir/lib/libcharset.1.dylib" $out/lib/libgnucharset.1.dylib
          cp ${mpv}/include/mpv/*.h $out/include/mpv/

          # Transitive non-system dylib closure: FFmpeg (nixpkgs build) links
          # many optional codec libraries via absolute /nix/store paths. Walk
          # the otool -L graph and pull every referenced /nix/store dylib into
          # the bundle so nothing depends on the builder's store.
          python3 - "$out/lib" <<'PY'
          import os, subprocess, sys
          libdir = sys.argv[1]
          def deps_of(p):
              out = subprocess.run(["/usr/bin/otool", "-L", p], capture_output=True, text=True).stdout
              res = []
              for line in out.splitlines()[1:]:
                  d = line.strip().split(" (")[0].strip()
                  if d.startswith("/nix/store/"):
                      res.append(d)
              return res
          def copy_dep(r, base):
              target = os.path.join(libdir, base)
              # Never overwrite a file already copied into the bundle: two
              # nixpkgs variants may share a soname (e.g. libiconv.2.dylib)
              # while exporting different symbols. Keep the first (primary)
              # closure member and let the host script rewrite references to
              # that same bundled soname.
              if os.path.exists(target):
                  return False
              with open(r, "rb") as src, open(target, "wb") as dst:
                  dst.write(src.read())
              os.chmod(target, 0o755)
              return True
          done = set()
          queue = [os.path.join(libdir, f) for f in os.listdir(libdir) if f.endswith(".dylib")]
          while queue:
              p = queue.pop()
              real = os.path.realpath(p)
              if real in done or not os.path.exists(real):
                  continue
              done.add(real)
              for d in deps_of(real):
                  r = os.path.realpath(d)
                  if not os.path.exists(r):
                      continue
                  # copy under the referenced name (soname alias) as well as
                  # the real versioned name, so both otool names resolve.
                  for base in {os.path.basename(d), os.path.basename(r)}:
                      copy_dep(r, base)
                  queue.append(r)
          print("closure dylibs:", len(os.listdir(libdir)))
          PY
        '';
      };

      # License texts collected from the pinned sources for the bundle. Only
      # sources already available without extra downloads are copied; the rest
      # of the dependency license identifiers come from nixpkgs metadata.
      licenses = pkgs.runCommand "libmpv-gpu-next-licenses" { } ''
        mkdir -p $out
        cp ${mpvSource}/LICENSE.LGPL $out/mpv-LICENSE.LGPL
        cp ${mpvSource}/LICENSE.GPL $out/mpv-LICENSE.GPL 2>/dev/null || true
        cp ${libplacebo.src}/LICENSE $out/libplacebo-LICENSE 2>/dev/null || true
        cat > $out/LICENSE-SUMMARY.txt <<EOF
        libmpv (mpv @ ${versions.mpvCommit}) : LGPL-2.1-or-later (see mpv-LICENSE.LGPL)
        libplacebo @ ${versions.libplaceboVersion} : LGPL-2.1-or-later (see libplacebo-LICENSE)
        FFmpeg @ ${deps.ffmpeg.version} : ${builtins.toJSON deps.ffmpeg.meta.license}
        libass @ ${deps.libass.version} : ${builtins.toJSON deps.libass.meta.license}
        FreeType @ ${deps.freetype.version} : ${builtins.toJSON deps.freetype.meta.license}
        HarfBuzz @ ${deps.harfbuzz.version} : ${builtins.toJSON deps.harfbuzz.meta.license}
        FriBidi @ ${deps.fribidi.version} : ${builtins.toJSON deps.fribidi.meta.license}
        libpng @ ${deps.libpng.version} : ${builtins.toJSON deps.libpng.meta.license}
        libxml2 @ ${deps.libxml2.version} : ${builtins.toJSON deps.libxml2.meta.license}
        mbedTLS @ ${deps.mbedtls.version} : ${builtins.toJSON deps.mbedtls.meta.license}
        dav1d @ ${deps.dav1d.version} : ${builtins.toJSON deps.dav1d.meta.license}
        uchardet @ ${deps.libuchardet.version} : ${builtins.toJSON deps.libuchardet.meta.license}
        shaderc @ ${deps.shaderc.version} : ${builtins.toJSON deps.shaderc.meta.license}
        glslang @ ${deps.glslang.version} : ${builtins.toJSON deps.glslang.meta.license}
        EOF
      '';

      # Resolved dependency versions, read from the built package metadata so
      # the manifest reflects what actually built (never hand-filled).
      versionsJson = pkgs.writeText "versions.json" (builtins.toJSON {
        mpvCommit = versions.mpvCommit;
        minOSVersion = versions.minOSVersion;
        bundleVersion = versions.bundleVersion;
        libplacebo = libplacebo.version;
        ffmpeg = deps.ffmpeg.version;
        libass = deps.libass.version;
        freetype = deps.freetype.version;
        harfbuzz = deps.harfbuzz.version;
        fribidi = deps.fribidi.version;
        libpng = deps.libpng.version;
        libxml2 = deps.libxml2.version;
        mbedtls = deps.mbedtls.version;
        dav1d = deps.dav1d.version;
        libuchardet = deps.libuchardet.version;
        shaderc = deps.shaderc.version;
        glslang = deps.glslang.version;
        vulkan-loader = deps.vulkan-loader.version;
        lcms2 = deps.lcms2.version;
        libdovi = deps.libdovi.version;
        libiconv = deps.libiconv.version;
        nixpkgs = if (nixpkgs.rev or "") != "" then nixpkgs.rev
                  else lib.fileContents "${nixpkgs}/.git-revision";
        upstreamLibmpvDarwinBuild = versions.upstreamRev;
      });
      in
      {
        packages = {
          libs = libs;
          versions-json = versionsJson;
          inherit licenses;
          default = libs;
        };

        devShells.default = pkgs.mkShellNoCC {
          packages = [
            pkgs.meson
            pkgs.ninja
            pkgs.pkg-config
            pkgs.python3
          ];
        };
      };
    in
    {
      packages = {
        aarch64-darwin = (mkSystem "aarch64-darwin").packages;
        x86_64-darwin = (mkSystem "x86_64-darwin").packages;
      };

      devShells = {
        aarch64-darwin = (mkSystem "aarch64-darwin").devShells;
        x86_64-darwin = (mkSystem "x86_64-darwin").devShells;
      };
    };
}

"""Build the Linux libmpv + libplacebo artifacts inside an Ubuntu 24.04 job."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
pin = json.loads((ROOT / "source.json").read_text())
stage = Path(sys.argv[1]).resolve()
arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}[platform.machine()]
assert stage.is_dir()
libdir = stage / "lib"
libdir.mkdir(exist_ok=True)


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Build:
    def __init__(self, work: Path) -> None:
        self.work = work
        self.prefix = work / "prefix"
        self.pkgdir = work / "pkgconfig"
        self.pkgdir.mkdir()
        self.env = os.environ | {
            "PKG_CONFIG_PATH": str(self.pkgdir),
            "PKG_CONFIG_LIBDIR": f"{self.pkgdir}:/usr/lib/x86_64-linux-gnu/pkgconfig:/usr/lib/aarch64-linux-gnu/pkgconfig:/usr/share/pkgconfig",
        }

    def run(self, cmd: list[str], *, cwd: Path, log: Path) -> str:
        with log.open("w") as out:
            res = subprocess.run(cmd, cwd=cwd, env=self.env, stdout=out, stderr=subprocess.STDOUT)
        if res.returncode:
            print("".join(log.read_text(errors="replace").splitlines(keepends=True)[-95:]), file=sys.stderr)
            raise SystemExit(f"failed: {' '.join(cmd)}")
        return log.read_text()



work = Path(tempfile.mkdtemp(prefix="libmpv-source-", dir=stage.parent))
b = Build(work)
sources = work / "sources"
sources.mkdir()
try:
    archive = sources / "mpv.tar.gz"
    url = f"https://github.com/mpv-player/mpv/archive/{pin['mpvCommit']}.tar.gz"
    b.run(["curl", "-LsSf", "--retry", "3", "--retry-all-errors", "--connect-timeout", "35",
           "--max-time", "180", "-o", str(archive), url], cwd=work, log=work / "fetch-mpv.log")
    if sha(archive) != pin["mpvSourceSha256"]:
        raise SystemExit(f"mpv source archive hash mismatch: {sha(archive)}")
    mpv = sources / "mpv"
    mpv.mkdir()
    b.run([sys.executable, str(ROOT / "source.py"), str(archive), "extract", str(mpv)], cwd=work, log=work / "patches.log")
    mpv = next(mpv.iterdir())
    # Distribution headers and codecs come from the supported runner; both
    # mpv and libplacebo are pinned source builds, never distro libmpv binaries.
    b.env["DEBIAN_FRONTEND"] = "noninteractive"
    b.run(["sudo", "apt-get", "update"], cwd=work, log=work / "apt-update.log")
    b.run(["sudo", "apt-get", "install", "-y", "--no-install-recommends", "build-essential", "meson",
           "ninja-build", "pkg-config", "patchelf", "python3-glad", "python3-jinja2", "libass-dev",
           "libavcodec-dev", "libavfilter-dev", "libavformat-dev", "libavdevice-dev",
           "libavutil-dev", "libswresample-dev", "libswscale-dev", "libvulkan-dev",
           "libshaderc-dev", "libuchardet-dev", "libdisplay-info-dev",
           "libgl-dev", "libegl-dev", "libglx-dev",
           "libarchive-dev", "libbluray-dev", "libdvdnav-dev", "libcdio-paranoia-dev",
           "liblcms2-dev", "libzimg-dev", "libjpeg-dev", "libcurl4-openssl-dev",
           "libva-dev", "libpulse-dev", "libpipewire-0.3-dev", "libasound2-dev",
           "libwayland-dev", "libxkbcommon-dev", "libgbm-dev", "libdrm-dev", "libx11-dev",
           "libxext-dev", "libxfixes-dev", "libxss-dev", "libxpresent-dev", "libxrandr-dev"],
          cwd=work, log=work / "apt-install.log")
    vulkan_headers = sources / "vulkan-headers.tar.gz"
    b.run(["curl", "-LfsS", "--retry", "3", "--retry-all-errors", "--connect-timeout", "35",
           "--max-time", "180", "-o", str(vulkan_headers),
           "https://github.com/KhronosGroup/Vulkan-Headers/archive/refs/tags/v1.4.341.tar.gz"],
          cwd=sources, log=work / "fetch-vulkan-headers.log")
    assert sha(vulkan_headers) == "8876aad926b2e72bdefddc34885472d5332e2d20aa3ed57313466f0bc982cf3f"
    lp_archive = sources / "libplacebo.tar.gz"
    b.run(["curl", "-LfsS", "--retry", "3", "--retry-all-errors", "--connect-timeout", "35",
           "--max-time", "180", "-o", str(lp_archive),
           f"{pin['libplaceboRepo']}/-/archive/v{pin['libplaceboVersion']}/libplacebo-v{pin['libplaceboVersion']}.tar.gz"],
          cwd=sources, log=work / "fetch-libplacebo.log")
    lp_src = sources / "libplacebo"
    b.run([sys.executable, str(ROOT / "source.py"), str(lp_archive), "extract", str(lp_src),
           "--component", "libplacebo"], cwd=work, log=work / "patch-libplacebo.log")
    lp = next(lp_src.iterdir())
    assert (lp / "src/dispatch.c").read_text().count("pl_tex_size") >= 2
    vk_stage = sources / "vulkan-headers"
    vk_stage.mkdir()
    b.run(["tar", "-xzf", str(vulkan_headers), "--strip-components=1", "-C", str(vk_stage)], cwd=sources, log=work / "extract-vulkan-headers.log")
    (lp / "3rdparty/Vulkan-Headers/include").mkdir(parents=True)
    shutil.copytree(vk_stage / "include", lp / "3rdparty/Vulkan-Headers/include", dirs_exist_ok=True)
    (lp / "3rdparty/Vulkan-Headers/registry").mkdir()
    shutil.copy2(vk_stage / "registry/vk.xml", lp / "3rdparty/Vulkan-Headers/registry/vk.xml")
    # Ubuntu 24.04's loader package only advertises Vulkan 1.3; compile mpv
    # against the pinned 1.4 headers while still linking the host libvulkan.
    (b.pkgdir / "vulkan.pc").write_text(
        "prefix=/usr/include\nlibdir=/usr/lib\n"
        "Name: Vulkan\nDescription: Vulkan loader with pinned 1.4 headers\n"
        "Version: 1.4.341\n"
        f"Cflags: -I{lp / '3rdparty/Vulkan-Headers/include'}\n"
        "Libs: -lvulkan\n"
    )

    def configure_meson(build: Path, src: Path, options: list[str], log: str) -> None:
        b.run(["meson", "setup", str(build), str(src), "--prefix=/staged",
               "--libdir=lib", "--buildtype=release", "--wrap-mode=nodownload", *options],
              cwd=work, log=work / log)
        b.run(["ninja", "-C", str(build), "-j", str(os.cpu_count() or 2), "install"],
              cwd=work, log=work / (log + "-build.log"))

    # Export the freshly built libplacebo to the system pkg-config search path.
    b.env["DESTDIR"] = str(b.prefix)
    lp_prefix = work / "lp-export"
    b.run(["meson", "setup", str(work / "placebo-build"), str(lp), "--prefix=/staged",
           "--libdir=lib", "--buildtype=release", "--wrap-mode=nodownload",
           "-Ddemos=false", "-Dtests=false", "-Dglslang=disabled", "-Dopengl=enabled",
           "-Dvulkan=enabled", "-Dshaderc=enabled", "-Dd3d11=disabled", "-Dlcms=enabled"],
          cwd=work, log=work / "configure-libplacebo.log")
    b.run(["ninja", "-C", str(work / "placebo-build"), "-j", str(os.cpu_count() or 2)],
          cwd=work, log=work / "configure-libplacebo.log-build.log")
    b.run(["meson", "install", "-C", str(work / "placebo-build"), "--destdir", str(lp_prefix)],
          cwd=work, log=work / "install-libplacebo.log")
    # Meson's DESTDIR layout puts libraries under <destdir>/<prefix>/lib.
    # Flatten that stage into a predictable prefix for mpv and later closure copying.
    staged_lib = next(
        (p for p in lp_prefix.rglob("libplacebo.so*") if p.is_file() or p.is_symlink()),
        None,
    )
    if staged_lib is None:
        raise SystemExit(f"missing installed libplacebo.so beneath {lp_prefix}")
    (lp_prefix / "lib").mkdir(exist_ok=True)
    for item in staged_lib.parent.glob("libplacebo.so*"):
        dst = lp_prefix / "lib" / item.name
        if dst.exists() or dst.is_symlink():
            continue
        if item.is_symlink():
            dst.symlink_to(item.resolve().relative_to(item.parent.resolve()))
        else:
            shutil.copy2(item, dst)
    if not (lp_prefix / "lib/libplacebo.so").exists():
        fallback = lp_prefix / "lib" / staged_lib.name
        if fallback.exists():
            fallback.symlink_to(staged_lib.name)
        else:
            raise SystemExit(f"libplacebo.so symlink missing beneath {lp_prefix}")
    # Some Meson releases do not copy public headers into a custom DESTDIR.
    # Export the source headers and generated config explicitly, and reject a
    # build whose public header cannot actually be found by the compiler.
    if not (lp_prefix / "include/libplacebo").is_dir():
        (lp_prefix / "include").mkdir(exist_ok=True)
        shutil.copytree(lp / "src/include/libplacebo", lp_prefix / "include/libplacebo")
    staged_include = lp_prefix / "include/libplacebo"
    if not (staged_include / "colorspace.h").is_file():
        shutil.copytree(lp / "src/include/libplacebo", staged_include, dirs_exist_ok=True)
    if not (staged_include / "config.h").is_file():
        config = next(
            (p for p in (work / "placebo-build").rglob("config.h") if "include/libplacebo" in p.as_posix()),
            None,
        )
        if config is None:
            config = next((work / "placebo-build").rglob("config.h"), None)
        if config is None:
            raise SystemExit("libplacebo generated config.h is missing")
        shutil.copy2(config, staged_include / "config.h")
    if not (staged_include / "colorspace.h").is_file():
        raise SystemExit("libplacebo public colorspace header is missing")
    # The staged export lives in a stable path beyond DESTDIR=/staged so mpv
    # resolves headers and the shared library from our patched libplacebo build.
    (b.pkgdir / "libplacebo.pc").write_text(
        f"prefix={lp_prefix}\nlibdir=${{prefix}}/lib\nincludedir=${{prefix}}/include\n\n"
        "Name: libplacebo\nDescription: Reusable library for GPU-accelerated video/image rendering\n\n"
        f"Version: {pin['libplaceboVersion']}\n"
        "Libs: -L${libdir} -lplacebo\n"
        "Cflags: -I${includedir}\n"
        "pl_has_opengl=1\npl_has_vulkan=1\npl_has_shaderc=1\npl_has_d3d11=0\npl_has_lcms=1\n"
    )
    flags = [
        "-Dlibmpv=true", "-Dcplayer=false", "-Dtests=false", "-Dmanpage-build=disabled",
        "-Dhtml-build=disabled", "-Dpdf-build=disabled", "-Diconv=enabled", "-Duchardet=enabled",
        "-Dzlib=enabled", "-Dlibarchive=enabled", "-Dlibcurl=enabled", "-Dlua=disabled",
        "-Djavascript=disabled", "-Dlcms2=enabled", "-Dlibbluray=enabled", "-Ddvdnav=enabled",
        "-Dcdda=enabled", "-Ddvbin=disabled", "-Dzimg=enabled", "-Drubberband=disabled",
        "-Dsdl2-video=disabled", "-Dsdl2-audio=disabled", "-Dsdl2-gamepad=disabled",
        "-Dcplugins=disabled", "-Dvector=disabled", "-Dgpl=true", "-Dgl=enabled", "-Dplain-gl=enabled",
        "-Degl=enabled", "-Dgl-x11=enabled", "-Dx11=enabled", "-Dx11-clipboard=disabled",
        "-Dwayland=disabled", "-Ddmabuf-wayland=disabled", "-Dvaapi=enabled", "-Dvaapi-x11=enabled", "-Dvaapi-drm=enabled",
        "-Dvaapi-wayland=disabled", "-Dvulkan=enabled", "-Dvdpau=disabled",
        "-Dcaca=disabled", "-Dsixel=disabled", "-Djpeg=enabled", "-Dalsa=enabled",
        "-Dpulse=enabled", "-Dpipewire=enabled", "-Djack=disabled", "-Dopenal=disabled",
        "-Dsndio=disabled", "-Doss-audio=disabled",
        "-Dshaderc=disabled", "-Dspirv-cross=disabled", "-Dvapoursynth=disabled",
        "-Ddrm=enabled", "-Dgbm=enabled", "-Dd3d-hwaccel=disabled", "-Dcuda-hwaccel=disabled",
        "-Dcuda-interop=disabled", "-Dgl-cocoa=disabled", "-Dvideotoolbox-pl=disabled",
        "-Dvideotoolbox-gl=disabled", "-Dgl-win32=disabled", "-Dgl-dxinterop=disabled",
        "-Dd3d11=disabled", "-Dsubrandr=disabled",
    ]
    # -z relro --as-needed are normal distro link defaults. Libs are only copied from our stage.
    configure_meson(work / "mpv-build", mpv, flags, "configure-mpv.log")
    installed = list(b.prefix.rglob("libmpv.so.2"))
    if len(installed) != 1:
        raise SystemExit(f"expected one installed libmpv.so.2, got {installed}")
    libmpv = installed[0]
    staged = libmpv.parent
    shutil.copy2(libmpv, libdir / "libmpv.so.2")
    needed = b.run(["readelf", "-W", "-d", str(libmpv)], cwd=work, log=work / "readelf.log")
    wanted = {ln.split("[", 1)[1].split("]", 1)[0] for ln in needed.splitlines() if "(NEEDED)" in ln}
    wanted.discard("ld-linux-x86-64.so.2")
    wanted.discard("ld-linux-aarch64.so.1")
    # Bundle packages from the same glibc 2.39 runner, not installed host libraries or compiler tools.
    system = {"libc.so.6", "libm.so.6", "libdl.so.2", "librt.so.1", "libpthread.so.0", "libresolv.so.2"}
    # The target runner owns these ABI-specific libraries; shipping them breaks other distros.
    # Match sonames or exact runtime families, never bare prefixes: libX11-xcb and
    # libcairo-gobject are codec/libmpv dependencies and must stay inside the SDK.
    runtime_owner_patterns = tuple(re.compile(pattern) for pattern in (
        r"^libGL\.so\.", r"^libGLX\.so\.", r"^libGLX_", r"^libGLESv2\.so\.",
        r"^libGLESv1_CM\.so\.", r"^libEGL\.so\.", r"^libOpenGL\.so\.",
        r"^libgbm\.so\.", r"^libdrm[a-z_]*\.so\.", r"^libwayland-", r"^libxkbcommon(?:-[^/]+)?\.so\.",
        r"^libpulse\.so\.", r"^libgtk-", r"^libgdk-", r"^libpango(?:-[^/]+)?\.so\.",
        r"^libcairo\.so\.", r"^libatk", r"^libharfbuzz\.so\.", r"^libfreetype\.so\.",
        r"^libfontconfig\.so\.", r"^libepoxy\.so\.", r"^libX11\.so\.",
        r"^libasound\.so\.", r"^libjack\.so\.", r"^libSystemd\.so\.", r"^libstdc\+\+\.so\.", r"^libgcc_s\.so\.", r"^libgallium-",
    ))
    runtime_dirs = [Path("/usr/lib") / (f"{'x86_64' if arch == 'x64' else 'aarch64'}-linux-gnu")]
    runtime_dirs.extend(p.parent for p in runtime_dirs[0].glob("*/*.so*") if p.is_file())
    index = {p.name: p for p in staged.glob("*.so*") if p.is_file() and not p.is_symlink()}
    index.update({p.name: p.resolve() for p in staged.glob("*.so*") if p.is_symlink()})
    index.update({p.name: p.resolve() for p in (lp_prefix / "lib").glob("libplacebo.so*") if p.exists()})
    for runtime_dir in runtime_dirs:
        for p in runtime_dir.glob("*.so*"):
            if p.is_file() or p.is_symlink():
                index.setdefault(p.name, p.resolve() if p.is_symlink() else p)

    def read_needed(path: Path) -> list[str]:
        out = subprocess.run(["readelf", "-W", "-d", str(path)], capture_output=True, text=True, check=True).stdout
        return re.findall(r"\(NEEDED\).*?\[([^]]+)\]", out)

    def is_system_library(name: str) -> bool:
        if name in system or name.startswith(("ld-linux", "libstdc++")):
            return True
        return any(pattern.match(name) for pattern in runtime_owner_patterns)

    pending = [libmpv]
    seen = set()

    while pending:
        source_lib = pending.pop()
        for name in read_needed(source_lib):
            if name in seen or is_system_library(name):
                continue
            seen.add(name)
            p = index.get(name)
            if p is None:
                raise SystemExit(f"cannot resolve runtime dependency or input: {name}")
            if not p.is_file():
                raise SystemExit(f"cannot resolve runtime dependency or input: {name}")
            dest = libdir / name
            if not dest.exists():
                shutil.copy2(p, dest)
            pending.append(p)

    # Verify every NEEDED entry of every bundled ELF is either in the SDK or
    # deliberately owned by the target libc/C toolchain/desktop stack.  The
    # old single `ldd` check passed because the CI image already had the missing
    # libcurl/libcdio/SSL dependencies installed on the host.
    unresolved = []
    for bundled in sorted(libdir.glob("*.so*")):
        if not bundled.is_file() or bundled.is_symlink():
            continue
        for dep in read_needed(bundled):
            if dep in system or is_system_library(dep):
                continue
            if not (libdir / dep).exists():
                unresolved.append(f"{bundled.name} -> {dep}")
    if unresolved:
        raise SystemExit("runtime closure is incomplete: " + "; ".join(unresolved))

    # This is a shared runtime tree: all ELF dependency lookups are by $ORIGIN, not a builder path.
    for p in libdir.glob("*.so*"):
        b.run(["patchelf", "--set-rpath", "$ORIGIN", str(p)], cwd=work, log=work / "patch-elf.log")
    # Readelf inspection follows path relocation; all bundled runtimes must be self-contained.
    shutil.copytree(mpv / "include/mpv", stage / "include/mpv")
    (stage / "licenses").mkdir()
    for name in ("LICENSE.LGPL", "LICENSE.GPL"):
        shutil.copy2(mpv / name, stage / "licenses" / ("mpv-" + name))
    shutil.copy2(lp / "LICENSE", stage / "licenses/libplacebo-LICENSE")
    assert (mpv / "common/version.h.in").read_text().count(f'"{pin["mpvVersion"]}"') == 1
    version = b.run(["strings", str(libdir / "libmpv.so.2")], cwd=work, log=work / "version.log")
    assert f"mpv {pin['mpvVersion']}" in version.splitlines(), (version, pin["mpvVersion"])
    syms = b.run(["nm", "-D", "--defined-only", str(libdir / "libmpv.so.2")], cwd=work, log=work / "nm.log")
    assert all(s in syms for s in ("mpv_create", "mpv_client_api_version", "mpv_render_context_create"))
    # Resolve runtime dependencies with the bundle as the only non-system path.
    ldd_env = b.env | {"LD_LIBRARY_PATH": str(libdir)}
    with (work / "ldd.log").open("w") as ldd_log:
        ldd_run = subprocess.run(["ldd", "-r", str(libdir / "libmpv.so.2")], cwd=work,
                                 env=ldd_env, stdout=ldd_log, stderr=subprocess.STDOUT)
    ldd = (work / "ldd.log").read_text()
    if ldd_run.returncode:
        raise SystemExit(ldd[-2400:])
    if "not found" in ldd or "undefined symbol" in ldd:
        raise SystemExit(ldd[-2400:])
    libmpv_header = (stage / "include/mpv/client.h").read_text()
    api = re.search(r"MPV_CLIENT_API_VERSION\s+MPV_MAKE_VERSION\((\d+), (\d+)\)", libmpv_header)
    assert api and int(api.group(1)) >= 2
    bundle = stage / f"libmpv-xcframeworks_{pin['mpvVersion']}-gpu-next"
    bundle.mkdir()
    for name in ("include", "lib", "licenses"):
        (stage / name).rename(bundle / name)
    manifest = {
        "schemaVersion": 1, "platform": "linux", "arch": arch, "packageVersion": pin["mpvVersion"],
        "bundle": bundle.name,
        "architectures": ["x86_64" if arch == "x64" else "aarch64"],
        "mpvCommit": pin["mpvCommit"], "mpvVersion": pin["mpvVersion"],
        "clientApiVersion": ".".join(api.groups()), "gpl": True,
        "ffmpegVersion": b.run(["pkg-config", "--modversion", "libavcodec"], cwd=work, log=work / "ffver.log"),
        "libplaceboVersion": pin["libplaceboVersion"],
        "upstream": {"repo": "mpv-player/mpv", "commit": pin["mpvCommit"], "archiveSha256": pin["mpvSourceSha256"]},
        "features": {"gpuNext": True, "rendererParam": True, "vaapi": True, "vulkan": True,
                     "openglRenderAPI": True, "pgs": True, "gpl": True},
        "patches": pin["patches"],
        "sha256": {name: sha(bundle / "lib" / name) for name in sorted(p.name for p in (bundle / "lib").iterdir())},
    }
    manifest_text = json.dumps(manifest, indent=2) + "\n"
    (stage / "manifest.json").write_text(manifest_text)
    (bundle / "manifest.json").write_text(manifest_text)
    print(f"built {manifest['bundle']}, {len(manifest['sha256'])} bundled shared objects")
finally:
    shutil.rmtree(work, ignore_errors=True)

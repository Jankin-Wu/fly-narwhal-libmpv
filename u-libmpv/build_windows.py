"""Build Windows libmpv from pinned mpv source in the FFmpeg-Builds toolchain image."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
pin = json.loads((ROOT / "source.json").read_text())
arch = sys.argv[1]
assert arch in {"x64", "arm64"}
result = Path(sys.argv[2]).resolve()
bundle = result
(bundle / "include/mpv").mkdir(parents=True, exist_ok=True)
(bundle / "licenses").mkdir(exist_ok=True)
work = Path("/libmpv-work")
source = work / "mpv"
prefix = Path("/opt/ffbuild")
libs = work / "libs"


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(args: list[str], *, env: dict[str, str] | None = None, log: Path | None = None, cwd: Path | None = None) -> str:
    if log:
        with log.open("w") as out:
            p = subprocess.run(args, env=env, cwd=cwd, stdout=out, stderr=subprocess.STDOUT)
        if p.returncode:
            print("".join(log.read_text(errors="replace").splitlines(keepends=True)[-95:]), file=sys.stderr)
            raise SystemExit(f"failed: {' '.join(args)}")
        return log.read_text()
    return subprocess.check_output(args, env=env, cwd=cwd, text=True).strip()


# Cross-compiling checks compile targets without launching them. The image's
# /cross.meson runs x64 checks through Wine, which is unavailable here;
# the arm64 file already omits an executable wrapper.
cross_text = Path("/cross.meson").read_text()
cross_file = work / "cross.meson"
cross_file.write_text("\n".join(
    line for line in cross_text.splitlines() if not line.strip().startswith("exe_wrapper")
) + "\n")

ffmpeg_source = work / "ffmpeg"
ffmpeg_prefix = work / "ffmpeg-prefix"
if not (ffmpeg_prefix / "lib/pkgconfig/libavcodec.pc").is_file():
    ffmpeg_archive = work / "ffmpeg.tar.gz"
    assert sha(ffmpeg_archive) == pin["ffmpegSourceSha256"]
    ffmpeg_stage = work / "ffmpeg-src"
    if not ffmpeg_stage.exists():
        ffmpeg_stage.mkdir()
        run(["tar", "-xzf", str(ffmpeg_archive), "--strip-components=1", "-C", str(ffmpeg_stage)])
    ffmpeg_source = ffmpeg_stage
    ffmpeg_env = dict(os.environ)
    ffmpeg_env["PKG_CONFIG_LIBDIR"] = f"{prefix}/lib/pkgconfig:{prefix}/share/pkgconfig"
    ffmpeg_env["PKG_CONFIG_PATH"] = ""
    ffmpeg_env["FF_CFLAGS"] = ffmpeg_env.get("FF_CFLAGS", "")
    ffmpeg_env["FF_CXXFLAGS"] = ffmpeg_env.get("FF_CXXFLAGS", "")
    ffmpeg_env["FF_LDFLAGS"] = ffmpeg_env.get("FF_LDFLAGS", "")
    ffmpeg_env["FF_LDEXEFLAGS"] = ffmpeg_env.get("FF_LDEXEFLAGS", "")
    ffmpeg_env["FF_LIBS"] = ffmpeg_env.get("FF_LIBS", "")
    ffmpeg_env["FF_CONFIGURE"] = ffmpeg_env.get("FF_CONFIGURE", "").strip()
    configure = " ".join([
        "./configure", f"--prefix={ffmpeg_prefix}", "--pkg-config-flags=--static",
        os.environ["FFBUILD_TARGET_FLAGS"],
        ffmpeg_env["FF_CONFIGURE"],
        f'--extra-cflags={ffmpeg_env["FF_CFLAGS"]}',
        f'--extra-cxxflags={ffmpeg_env["FF_CXXFLAGS"]}',
        f'--extra-libs={ffmpeg_env["FF_LIBS"]}',
        f'--extra-ldflags={ffmpeg_env["FF_LDFLAGS"]}',
        f'--extra-ldexeflags={ffmpeg_env["FF_LDEXEFLAGS"]}',
        "--enable-gpl", "--enable-version3", "--disable-debug",
        f'--cc={os.environ["CC"]}', f'--cxx={os.environ["CXX"]}',
        f'--ar={os.environ["AR"]}', f'--ranlib={os.environ["RANLIB"]}', f'--nm={os.environ["NM"]}',
        "--enable-static", "--disable-shared", "--disable-doc", "--disable-programs",
        "--disable-librav1e", "--disable-librsvg", "--disable-openal",
    ])
    run(["bash", "-lc", configure], env=ffmpeg_env, cwd=ffmpeg_source, log=work / "configure-ffmpeg.log")
    run(["bash", "-lc", f"make -j{os.cpu_count() or 2}"], env=ffmpeg_env, cwd=ffmpeg_source, log=work / "compile-ffmpeg.log")
    run(["bash", "-lc", "make install"], env=ffmpeg_env, cwd=ffmpeg_source, log=work / "install-ffmpeg.log")

raw_source = work / "mpv.tar.gz"
if not source.exists():
    target = work / "mpv-patched"
    run([sys.executable, str(ROOT / "source.py"), str(raw_source), "extract", str(target)])
    next(target.iterdir()).rename(source)
assert sha(raw_source) == pin["mpvSourceSha256"]
assert (source / "video/out/gpu_next/video.c").read_text().count("async_upload") >= 2
lp_archive = work / "libplacebo.tar.gz"
if not (libs / "libplacebo.a").is_file():
    assert sha(lp_archive) == pin["libplaceboArchiveSha256"]
    raw_lp = work / "lp-patched"
    if not raw_lp.exists():
        run([sys.executable, str(ROOT / "source.py"), str(lp_archive), "extract", str(raw_lp), "--component", "libplacebo"])
    lp = next((work / "lp-patched").iterdir())
    assert (lp / "src/dispatch.c").read_text().count("pl_tex_size") >= 2
    # FFmpeg-Builds declares the cross-toolchain and static dependency flags in its image.
    build_env = dict(os.environ)
    suffix = "-arm64-w64-mingw32" if arch == "arm64" else "-w64-mingw32"
    prefix_arch = build_env["FFBUILD_CROSS_PREFIX"].rstrip("-")
    assert prefix_arch.endswith(suffix) or (
        arch == "arm64" and prefix_arch.startswith("aarch64-") and prefix_arch.endswith("-w64-mingw32")
    ), build_env["FFBUILD_CROSS_PREFIX"]
    build_env["PKG_CONFIG_PATH"] = f"{ffmpeg_prefix}/lib/pkgconfig:{build_env['FFBUILD_PREFIX']}/lib/pkgconfig"
    build_env["PKG_CONFIG_LIBDIR"] = f"{ffmpeg_prefix}/lib/pkgconfig:{build_env['FFBUILD_PREFIX']}/lib/pkgconfig:{build_env['FFBUILD_PREFIX']}/share/pkgconfig"
    build_env["CFLAGS"] = build_env.get("CFLAGS", "") + " -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=3"
    build_env["CXXFLAGS"] = build_env.get("CXXFLAGS", "") + " -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=3"
    # This image in 2026 is built on Ubuntu and has pip but not glad2.
    glad_dir = work / "glad-python"
    run([sys.executable, "-m", "pip", "install", "--no-cache-dir", "--target", str(glad_dir), "glad2==2.0.8"],
        env=build_env, log=work / "install-glad.log")
    build_env["PYTHONPATH"] = str(glad_dir) + (os.pathsep + build_env["PYTHONPATH"] if build_env.get("PYTHONPATH") else "")
    run(["meson", "setup", str(work / "build-lp"), str(lp), "--cross-file", str(cross_file),
         f"--prefix={work / 'staged-lp'}", "--libdir=lib", "--default-library=static", "--buildtype=release",
         "--prefer-static", "-Ddemos=false", "-Dtests=false", "-Dopengl=enabled", "-Dd3d11=enabled",
         "-Dshaderc=enabled", "-Dvulkan=enabled", "-Dvk-proc-addr=disabled", "-Dglslang=disabled", "-Dlcms=enabled",
         f"--pkg-config-path={build_env['PKG_CONFIG_PATH']}",
        f"-Dvulkan-registry={build_env['FFBUILD_PREFIX']}/share/vulkan/registry/vk.xml", "-Dxxhash=enabled", "-Dbench=false", "-Dfuzz=false"],
        env=build_env, log=work / "configure-libplacebo.log")
    run(["ninja", "-C", str(work / "build-lp"), "-j", str(os.cpu_count() or 2), "install"],
        env=build_env, log=work / "compile-libplacebo.log")
    shutil.copytree(work / "staged-lp/lib", libs, dirs_exist_ok=True)
    pc = next((work / "staged-lp").rglob("libplacebo.pc"))
    (libs / "pkgconfig").mkdir(exist_ok=True)
    shutil.copy2(pc, libs / "pkgconfig/libplacebo.pc")

# Match upstream mpv's own full Windows CI invocation while enforcing the shared feature set.
build_env = dict(os.environ)
build_env.update(
    FFBUILD_PREFIX=os.environ["FFBUILD_PREFIX"],
    PKG_CONFIG_PATH=f"{libs}/pkgconfig:{ffmpeg_prefix}/lib/pkgconfig:{prefix}/lib/pkgconfig",
    PKG_CONFIG_LIBDIR=f"{libs}/pkgconfig:{ffmpeg_prefix}/lib/pkgconfig:{prefix}/lib/pkgconfig",
    FF_CFLAGS=os.environ.get("FF_CFLAGS", ""),
    FF_CXXFLAGS=os.environ.get("FF_CXXFLAGS", ""),
    FF_LDFLAGS=os.environ.get("FF_LDFLAGS", ""),
    FF_LDEXEFLAGS=os.environ.get("FF_LDEXEFLAGS", ""),
    FF_LIBS=os.environ.get("FF_LIBS", ""),
)
# FFmpeg-Builds removes DLL import libraries from the compiler sysroot, but
# Meson's find_library probe does not use the per-target link args. Give it
# empty import stubs for the Windows system libraries mpv links at runtime.
windows_system_libraries = ("avrt", "dwmapi", "gdi32", "imm32", "ole32", "pathcch",
                            "shcore", "user32", "uuid", "uxtheme", "version", "winmm")
tmp_lib = work / "windows-system-imports"
tmp_lib.mkdir()
(tmp_lib / "link.def").write_text("".join(f"LIBRARY {name}.dll\n" for name in windows_system_libraries))
run([build_env["FFBUILD_CROSS_PREFIX"] + "dlltool", "-a", "-k",
     "-d", str(tmp_lib / "link.def"), "-l", str(tmp_lib / "libuser32.a")], env=build_env, cwd=tmp_lib)
for name in windows_system_libraries:
    if name != "user32":
        shutil.copy2(tmp_lib / "libuser32.a", tmp_lib / f"lib{name}.a")
build_env["LIBRARY_PATH"] = f"{tmp_lib}:{build_env.get('LIBRARY_PATH', '')}"
build_env["LDFLAGS"] = f"{build_env.get('LDFLAGS', '')} -L{tmp_lib}"
build_env["CFLAGS"] = f"{build_env.get('CFLAGS', '')} -L{tmp_lib}"
cross_file.write_text(cross_file.read_text() + f"\n[built-in options]\nc_link_args = ['-L{tmp_lib}']\n")
mpv_args = [
    "meson", "setup", str(work / "build-mpv"), str(source), "--cross-file", str(cross_file),
    "--buildtype=release", f"--prefix={work / 'staged-mpv'}", "--libdir=lib", "--default-library=shared",
    "--prefer-static", "-Dgpl=true", "-Dlibmpv=true", "-Dcplayer=false", "-Dwin32-smtc=disabled",
    "-Dgl=enabled", "-Degl-angle=disabled", "-Dplain-gl=enabled", "-Dvulkan=disabled",
    "-Dd3d11=enabled", "-Dd3d-hwaccel=enabled", "-Djavascript=disabled", "-Dlua=disabled",
    "-Dlibcurl=enabled", "-Dmanpage-build=disabled", "-Dhtml-build=disabled", "-Dpdf-build=disabled",
    "-Dshaderc=enabled", "-Dspirv-cross=enabled", "-Dtests=false", "-Duchardet=disabled",
    "-Dlibarchive=disabled", "-Dlibbluray=disabled", "-Ddvdnav=disabled", "-Dsubrandr=disabled",
    "-Dlcms2=disabled", "-Dzimg=disabled", "-Dopenal=disabled", "-Dvapoursynth=disabled",
    "-Dc_link_args=" + build_env.get("FF_LIBS", "") + " -L" + str(tmp_lib) + " -L" + str(libs) + "/lib -L" + str(prefix) + "/lib -liconv",
    "-Dcpp_link_args=" + build_env.get("FF_LIBS", "") + " -L" + str(tmp_lib) + " -L" + str(libs) + "/lib -L" + str(prefix) + "/lib -liconv",
    "-Dc_args=-L" + str(tmp_lib) + " -L" + str(libs) + "/lib -L" + str(prefix) + "/lib",
]
try:
    run(mpv_args, env=build_env, log=work / "configure-mpv.log")
except SystemExit:
    meson_log = work / "build-mpv" / "meson-logs" / "meson-log.txt"
    if meson_log.is_file():
        lines = meson_log.read_text(errors="replace").splitlines()
        print("\n".join(lines[-120:]), file=sys.stderr)
    raise
run(["ninja", "-C", str(work / "build-mpv"), "-j", str(os.cpu_count() or 2)],
    env=build_env, log=work / "compile-mpv.log")
# Every optional package is linked static by --prefer-static. Do not ship an
# incomplete shared dependency closure in the archive.
for n in ("libmpv-2.dll", "libmpv.dll.a"):
    shutil.copy2(work / "build-mpv" / n, bundle / n)
objdump = build_env["FFBUILD_CROSS_PREFIX"] + "objdump"
imports = run([objdump, "-p", str(bundle / "libmpv-2.dll")], env=build_env).splitlines()
runtime_dlls = sorted({line.split("DLL Name:", 1)[1].strip() for line in imports if "DLL Name:" in line})
unexpected = [n for n in runtime_dlls if not n.lower().startswith((
    "kernel32.dll", "user32.dll", "gdi32.dll", "advapi32.dll", "shell32.dll", "ole32.dll", "oleaut32.dll",
    "ws2_32.dll", "winmm.dll", "bcrypt.dll", "crypt32.dll", "dwmapi.dll", "comdlg32.dll", "comctl32.dll",
    "shlwapi.dll", "version.dll", "dbghelp.dll", "d3d11.dll", "dxgi.dll", "d3d9.dll", "ddraw.dll", "uxtheme.dll",
    "winspool.drv", "wldap32.dll", "secur32.dll", "ntdll.dll", "api-ms-", "ext-ms-",
    "avicap32.dll", "avrt.dll", "cfgmgr32.dll", "dwrite.dll", "imm32.dll", "iphlpapi.dll",
    "opengl32.dll", "rpcrt4.dll", "shcore.dll", "usp10.dll", "wsock32.dll", "d2d1.dll",
    "ncrypt.dll", "normaliz.dll", "libgcc_s_seh-1.dll",
))]
assert not unexpected, unexpected
(work / "runtime-dlls.txt").write_text("".join(n + "\n" for n in runtime_dlls))
for f in (source / "include/mpv").glob("*.h"):
    shutil.copy2(f, bundle / "include/mpv" / f.name)
for n in ("LICENSE.GPL", "LICENSE.LGPL"):
    shutil.copy2(source / n, bundle / f"licenses/mpv-{n}")
shutil.copy2(next((work / "lp-patched").rglob("LICENSE")), bundle / "licenses/libplacebo-LICENSE")
for license_name in ("COPYING.GPLv3", "COPYING.GPLv2", "COPYING.LGPLv2.1"):
    license_file = ffmpeg_stage / license_name
    if license_file.is_file():
        shutil.copy2(license_file, bundle / "licenses" / ("ffmpeg-" + license_name))
api = re.search(r"MPV_CLIENT_API_VERSION\s+MPV_MAKE_VERSION\((\d+), (\d+)\)", (bundle / "include/mpv/client.h").read_text())
assert api
manifest = {
    "schemaVersion": 1, "platform": "windows", "arch": arch, "packageVersion": pin["mpvVersion"],
    "bundle": f"libmpv-gpu-next-windows-{arch}-{pin['mpvVersion']}",
    "mpvVersion": pin["mpvVersion"], "mpvCommit": pin["mpvCommit"], "clientApiVersion": ".".join(api.groups()),
    "ffmpegVersion": run(["pkg-config", "--modversion", "libavcodec"], env=build_env),
    "libplaceboVersion": pin["libplaceboVersion"], "gpl": True,
    "features": {"gpuNext": True, "d3d11RenderAPI": True, "d3d11": True, "rendererParam": True,
                 "d3d11va": True, "pgs": True, "gpl": True},
    "patches": pin["patches"],
    "upstream": {"repo": "mpv-player/mpv", "commit": pin["mpvCommit"], "archiveSha256": pin["mpvSourceSha256"]},
    "sha256": {str(f.relative_to(bundle)): sha(f) for f in sorted(bundle.rglob("*")) if f.is_file()},
    "dllSha256": sha(bundle / "libmpv-2.dll"),
}
(bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
print(f"built {manifest['bundle']}, DLL sha256 {manifest['dllSha256']}")

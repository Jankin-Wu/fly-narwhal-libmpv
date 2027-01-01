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
    build_env["PKG_CONFIG_PATH"] = f"{build_env['FFBUILD_PREFIX']}/lib/pkgconfig"
    build_env["PKG_CONFIG_LIBDIR"] = f"{build_env['FFBUILD_PREFIX']}/lib/pkgconfig:{build_env['FFBUILD_PREFIX']}/share/pkgconfig"
    build_env["CFLAGS"] = build_env.get("CFLAGS", "") + " -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=3"
    build_env["CXXFLAGS"] = build_env.get("CXXFLAGS", "") + " -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=3"
    # This image in 2026 is built on Ubuntu and has pip but not glad2.
    glad_dir = work / "glad-python"
    run([sys.executable, "-m", "pip", "install", "--no-cache-dir", "--target", str(glad_dir), "glad2==2.0.8"],
        env=build_env, log=work / "install-glad.log")
    build_env["PYTHONPATH"] = str(glad_dir) + (os.pathsep + build_env["PYTHONPATH"] if build_env.get("PYTHONPATH") else "")
    run(["meson", "setup", str(work / "build-lp"), str(lp), "--cross-file", "/cross.meson",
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
    PKG_CONFIG_PATH=f"{libs}/pkgconfig:{prefix}/lib/pkgconfig",
    PKG_CONFIG_LIBDIR=f"{libs}/pkgconfig:{prefix}/lib/pkgconfig",
)
mpv_args = [
    "meson", "setup", str(work / "build-mpv"), str(source), "--cross-file", "/cross.meson",
    "--buildtype=release", f"--prefix={work / 'staged-mpv'}", "--libdir=lib", "--default-library=shared",
    "--prefer-static", "-Dgpl=true", "-Dlibmpv=true", "-Dcplayer=false", "-Dwin32-smtc=disabled",
    "-Dgl=enabled", "-Degl-angle=disabled", "-Dplain-gl=enabled", "-Dvulkan=disabled",
    "-Dd3d11=enabled", "-Dd3d-hwaccel=enabled", "-Djavascript=disabled", "-Dlua=disabled",
    "-Dlibcurl=enabled", "-Dmanpage-build=disabled", "-Dhtml-build=disabled", "-Dpdf-build=disabled",
    "-Dshaderc=enabled", "-Dspirv-cross=enabled", "-Dtests=false", "-Duchardet=disabled",
    "-Dlibarchive=disabled", "-Dlibbluray=disabled", "-Ddvdnav=disabled", "-Dsubrandr=disabled",
    "-Dlcms2=disabled", "-Dzimg=disabled", "-Dopenal=disabled", "-Dvapoursynth=disabled",
    "-Dc_link_args=" + build_env.get("FF_LIBS", "") + " -L" + str(libs) + "/lib -liconv",
    "-Dcpp_link_args=" + build_env.get("FF_LIBS", "") + " -L" + str(libs) + "/lib -liconv",
]
run(mpv_args, env=build_env, log=work / "configure-mpv.log")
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
))]
assert not unexpected, unexpected
(work / "runtime-dlls.txt").write_text("".join(n + "\n" for n in runtime_dlls))
for f in (source / "include/mpv").glob("*.h"):
    shutil.copy2(f, bundle / "include/mpv" / f.name)
for n in ("LICENSE.GPL", "LICENSE.LGPL"):
    shutil.copy2(source / n, bundle / "licenses/mpv-" + n)
shutil.copy2(next((work / "lp-patched").rglob("LICENSE")), bundle / "licenses/libplacebo-LICENSE")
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

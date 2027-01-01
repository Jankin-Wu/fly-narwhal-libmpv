"""Verify and assemble all artifacts produced by one source-build CI run."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
pin = json.loads((ROOT / "source.json").read_text())
version = pin["mpvVersion"]
assets = (
    ("macos", f"libmpv-gpu-next-macos-universal-{version}-gpu-next.tar.gz"),
    ("windows", f"libmpv-gpu-next-windows-x64-{version}.7z"),
    ("windows", f"libmpv-gpu-next-windows-arm64-{version}.7z"),
    ("linux", f"libmpv-gpu-next-linux-x64-{version}.tar.gz"),
    ("linux", f"libmpv-gpu-next-linux-arm64-{version}.tar.gz"),
)


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_bundle(root: Path, platform: str, arch: str) -> None:
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["mpvVersion"] == version and manifest["mpvCommit"] == pin["mpvCommit"]
    if platform != "macos":
        assert manifest["arch"] == arch
    else:
        assert manifest["arch"] == "arm64_x86_64"
    assert manifest["patches"] == pin["patches"]
    assert manifest["platform"] == platform, (platform, manifest.get("platform"))
    assert manifest["libplaceboVersion"] == pin["libplaceboVersion"]
    assert manifest["clientApiVersion"].split(".") >= pin["minimum"]["clientApi"].split(".")
    if platform == "macos":
        framework_bins = {
            Path(path).name: digest for path, digest in manifest["sha256"].items()
            if path.endswith("/Versions/A/" + Path(path).name)
        }
        assert "Mpv" in framework_bins
        for path, digest in manifest["sha256"].items():
            assert sha(root / path) == digest, path
        assert sha(root / "Mpv.xcframework/macos-arm64_x86_64/Mpv.framework/Versions/A/Mpv") == framework_bins["Mpv"]
        assert (root / "Mpv.xcframework/macos-arm64_x86_64/Mpv.framework/Versions/A/Mpv").is_file()
    else:
        for path, digest in manifest["sha256"].items():
            if platform == "linux":
                assert "/" not in path and (path.endswith((".dll", ".a", ".so")) or ".so." in path), path
                p = root / "lib" / path
                assert sha(p) == digest, (p, digest)
                headers = subprocess.check_output(["readelf", "-d", str(p)], text=True)
                assert "$ORIGIN" in headers and ("rpath" in headers.lower() or "runpath" in headers.lower()), p
            else:
                parts = Path(path).parts
                assert parts and ".." not in parts and not Path(path).is_absolute(), path
                p = (root / path).resolve()
                assert p.is_relative_to(root.resolve()), path
                assert sha(p) == digest, (p, digest)
    if platform == "linux":
        sub = ("x86_64", "aarch64")[arch == "arm64"]
        assert manifest["architectures"] == [sub]
        assert manifest["features"]["pgs"] is True and manifest["gpl"] is True
    elif platform == "windows":
        assert manifest["features"]["gpuNext"] and manifest["features"]["d3d11RenderAPI"] and manifest["features"]["pgs"]
        assert manifest["sha256"]["libmpv-2.dll"] == manifest["dllSha256"]
        assert manifest["gpl"] is True
    else:
        assert manifest["architectures"] == ["arm64", "x86_64"]
        assert manifest["features"]["gpuNext"] is True and manifest["features"]["openglRenderAPI"] is True
        assert manifest["gpl"] is False


def collect(sources: Path, dist: Path) -> None:
    dist.mkdir(exist_ok=True)
    results = []
    for platform, name in assets:
        arch = "arm64" if "-arm64-" in name else "x64"
        if platform in ("windows", "linux"):
            work = sources / f"{platform}-{arch}" / name
        else:
            work = sources / platform / name
        assert work.is_file(), f"missing source-built archive {work}"
        expected_sidecar = f"{sha(work)}  {name}"
        assert (work.parent / f"{name}.sha256").read_text().strip() == expected_sidecar, name
        sidecar = work.parent / (
            f"libmpv-xcframeworks_{version}-gpu-next.manifest.json"
            if platform == "macos" else f"{name}.manifest.json"
        )
        assert sidecar.is_file(), sidecar
        m = json.loads(sidecar.read_text())
        assert m["libplaceboVersion"] == pin["libplaceboVersion"]
        assert m["features"] and m["clientApiVersion"].split(".") >= pin["minimum"]["clientApi"].split(".")
        if "archive" in m:
            assert m["archive"] == {"file": name, "sha256": sha(work)}
        assert m["platform"] == platform and m["mpvCommit"] == pin["mpvCommit"] and m["patches"] == pin["patches"]
        for item in (work, sidecar, work.parent / f"{name}.sha256"):
            shutil.copy2(item, dist / item.name)
        results.append({"name": name, "sha256": sha(work), "platform": platform})
    extra = sources / "macos" / f"libmpv-xcframeworks_{version}-gpu-next.manifest.json"
    shutil.copy2(extra, dist / extra.name)
    evidence = {
        "schemaVersion": 1, "tag": pin["releaseTag"], "mpvCommit": pin["mpvCommit"],
        "mpvVersion": version, "mpvSourceSha256": pin["mpvSourceSha256"],
        "libplaceboVersion": pin["libplaceboVersion"], "libplaceboArchiveSha256": pin["libplaceboArchiveSha256"],
        "patches": pin["patches"], "assets": results,
        "evidence": "CI built from the pinned source and shared patch set, not a re-upload of platform releases",
    }
    out = dist / f"{pin['releaseTag']}-source-build.json"
    out.write_text(json.dumps(evidence, indent=2) + "\n")
    shutil.copy2(out, dist / "source-build.json")


def verify_dist(dist: Path) -> None:
    release = json.loads((dist / f"{pin['releaseTag']}-source-build.json").read_text())
    assert release["mpvCommit"] == pin["mpvCommit"] and release["tag"] == pin["releaseTag"]
    assert release["patches"] == pin["patches"] and len(release["assets"]) == len(assets)
    assert {a["name"] for a in release["assets"]} == {name for _, name in assets}
    assert len(list(dist.glob("*.sha256"))) == 5
    assert len(list(dist.glob("*.manifest.json"))) == 5
    for a in release["assets"]:
        p = dist / a["name"]
        assert sha(p) == a["sha256"]
        assert (dist / f"{p.name}.sha256").read_text().strip() == f"{a['sha256']}  {p.name}"


def verify_archive(path: Path) -> None:
    name = path.name
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        if name.endswith(".7z"):
            subprocess.run(["7z", "x", str(path), f"-o{d}", "-y"], check=True, stdout=subprocess.DEVNULL)
            common = subprocess.run(["cmake", "-E", "tar", "tf", str(path)], capture_output=True, text=True, check=True)
            names = {line.strip().lstrip("./") for line in common.stdout.splitlines()}
            assert {"manifest.json", "include/mpv/client.h", "libmpv-2.dll", "libmpv.dll.a"} <= names
            verify_bundle(d, "windows", "x64" if "-x64-" in name else "arm64")
        else:
            subprocess.run(["tar", "-xf", str(path), "-C", str(d)], check=True)
            if name.startswith("libmpv-gpu-next-linux-"):
                verify_bundle(next(d.iterdir()), "linux", "x64" if "-x64-" in name else "arm64")
            else:
                verify_bundle(next(d.iterdir()), "macos", "arm64_x86_64")


def check_windows(result: Path) -> None:
    arch = result.name
    assert arch in ("x64", "arm64")
    m = json.loads((result / "manifest.json").read_text())
    assert m["platform"] == "windows" and m["arch"] == arch and m["mpvVersion"] == version
    assert m["patches"] == pin["patches"] and m["features"]["d3d11RenderAPI"]
    dll = result / "libmpv-2.dll"
    assert sha(dll) == m["sha256"]["libmpv-2.dll"] == m["dllSha256"]
    data = dll.read_bytes()
    assert version.encode() in data and b"mpv_render_context_create" in data
    assert (result / "libmpv.dll.a").stat().st_size > 0


def finalise_macos(bundle: Path, versions_json: Path, output: Path) -> None:
    import runpy
    # Recompute the native framework table, checksums and client API, then attach
    # the shared build provenance. The generated base manifest is never trusted
    # as a source of dependency version or patch assertions.
    args = ["make-manifest.py", "--bundle-dir", str(bundle), "--versions-json", str(versions_json),
            "--versions-nix", str(ROOT.parent / "macos-gpu-next/nix/versions.nix"),
            "--min-os", pin["minimum"]["macos"], "--output", str(output)]
    module = runpy.run_path(str(ROOT.parent / "macos-gpu-next/scripts/make-manifest.py"))
    old_argv = sys.argv
    try:
        sys.argv = args
        module["main"]()
    finally:
        sys.argv = old_argv
    m = json.loads(output.read_text())
    m["arch"] = "arm64_x86_64"
    m.update(mpvVersion=version, mpvCommit=pin["mpvCommit"], patches=pin["patches"],
             libplaceboVersion=pin["libplaceboVersion"], gpl=False, platform="macos",
             arch="arm64_x86_64")
    m["features"]["rendererParam"] = True
    output.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n")
    verify_bundle(bundle, "macos", "arm64_x86_64")


if __name__ == "__main__":
    if sys.argv[1] == "collect":
        collect(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1] == "verify":
        verify_dist(Path(sys.argv[2]))
    elif sys.argv[1] == "check-windows":
        check_windows(Path(sys.argv[2]))
    elif sys.argv[1] == "manifest-macos":
        finalise_macos(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
    elif sys.argv[1] == "verify-archive":
        verify_archive(Path(sys.argv[2]))
    else:
        raise SystemExit("unsupported command")

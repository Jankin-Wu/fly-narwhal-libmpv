#!/usr/bin/env python3
"""Package pinned upstream Windows libmpv (gpu-next / D3D11) into a verified bundle.

Layout inside the produced .7z (all at archive root, matching CMake expectations):
  include/mpv/*.h
  libmpv.dll.a
  libmpv-2.dll
  manifest.json

Sidecars written next to the archive:
  <archive>.sha256          "<hex>  <filename>"
  <archive>.manifest.json   manifest.json content plus archiveName/archiveSha256

Uses only Python stdlib plus 7-Zip for archive extraction/creation.
"""

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REQUIRED_HEADERS = [
    "client.h",
    "render.h",
    "render_gl.h",
    "stream_cb.h",
]

REQUIRED_EXPORTS = [
    "mpv_client_api_version",
    "mpv_create",
    "mpv_destroy",
    "mpv_initialize",
    "mpv_command",
    "mpv_render_context_create",
    "mpv_render_context_render",
    "mpv_render_context_set_update_callback",
]

SCRIPT_DIR = Path(__file__).resolve().parent
LOCK_PATH = SCRIPT_DIR.parent / "upstream-lock.json"


def fail(msg: str) -> None:
    raise SystemExit(f"ERROR: {msg}")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compare_version(a: str, b: str) -> int:
    pa = [int(x) for x in a.split(".")]
    pb = [int(x) for x in b.split(".")]
    return (pa > pb) - (pa < pb)


def find_7z() -> str:
    for name in ("7z", "7z.exe", "7zz"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in (
        r"C:\Program Files\7-Zip\7z.exe",
        r"C:\Program Files (x86)\7-Zip\7z.exe",
    ):
        if os.path.isfile(candidate):
            return candidate
    fail("7-Zip (7z) not found on PATH or standard install locations")


def run_checked(cmd, cwd: Path | None = None) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        fail(
            f"Command failed ({proc.returncode}): {cmd}\n"
            f"stdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}"
        )


def extract_7z(sevenz: str, archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    run_checked([sevenz, "x", str(archive), f"-o{dest}", "-y", "-bso0", "-bsp0"])


def read_client_api_version(client_h: Path) -> tuple[int, int]:
    text = client_h.read_text(encoding="utf-8", errors="replace")
    m = re.search(
        r"#\s*define\s+MPV_CLIENT_API_VERSION\s+MPV_MAKE_VERSION\(\s*(\d+)\s*,\s*(\d+)\s*\)",
        text,
    )
    if not m:
        fail(f"Could not parse MPV_CLIENT_API_VERSION in {client_h}")
    return int(m.group(1)), int(m.group(2))


def parse_pe_exports_and_machine(dll_path: Path) -> tuple[int, list[str]]:
    data = dll_path.read_bytes()
    if data[:2] != b"MZ":
        fail(f"{dll_path} is not a PE file (missing MZ)")
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew : e_lfanew + 4] != b"PE\0\0":
        fail(f"{dll_path} missing PE signature")
    machine, num_sections, _, _, _, opt_size, _ = struct.unpack_from(
        "<HHIIIHH", data, e_lfanew + 4
    )
    opt_off = e_lfanew + 24
    magic = struct.unpack_from("<H", data, opt_off)[0]
    # DataDirectory[0] (Export Table): offset 112 for PE32+, 96 for PE32.
    dd_base = opt_off + (112 if magic == 0x20B else 96 if magic == 0x10B else 0)
    if dd_base == opt_off:
        fail(f"Unknown PE optional header magic 0x{magic:x}")
    export_rva, export_size = struct.unpack_from("<II", data, dd_base)
    if export_rva == 0 or export_size == 0:
        fail(f"{dll_path} has no export table")

    sec_off = opt_off + opt_size
    sections = []
    for i in range(num_sections):
        off = sec_off + i * 40
        _name, vsize, vaddr, raw_size, raw_ptr = struct.unpack_from(
            "<8sIIII", data, off
        )
        sections.append((vaddr, max(vsize, raw_size), raw_ptr))

    def rva_to_off(rva: int) -> int:
        for vaddr, span, raw_ptr in sections:
            if vaddr <= rva < vaddr + span:
                return raw_ptr + (rva - vaddr)
        fail(f"RVA 0x{rva:x} not mapped to any PE section")

    exp_off = rva_to_off(export_rva)
    _chars, _ts, _maj, _min, _name_rva, _ord_base, num_funcs, num_names = struct.unpack_from(
        "<IIHHIIII", data, exp_off
    )
    names_off = rva_to_off(struct.unpack_from("<I", data, exp_off + 32)[0])
    exports = []
    for i in range(num_names):
        name_rva = struct.unpack_from("<I", data, names_off + i * 4)[0]
        noff = rva_to_off(name_rva)
        end = data.index(b"\x00", noff)
        exports.append(data[noff:end].decode("ascii"))
    return machine, exports


def find_mpv_version_string(dll_path: Path) -> str:
    data = dll_path.read_bytes()
    m = re.search(rb"v0\.\d+\.\d+-\d+-g[0-9a-f]+", data)
    if not m:
        fail(f"Could not find mpv version string in {dll_path}")
    return m.group(0).decode("ascii")


def verify_bundle_dir(bundle: Path, arch: str, expected_dll_sha: str | None = None) -> dict:
    for header in REQUIRED_HEADERS:
        p = bundle / "include" / "mpv" / header
        if not p.is_file():
            fail(f"Missing header in bundle: include/mpv/{header}")
    for name in ("libmpv.dll.a", "libmpv-2.dll", "manifest.json"):
        if not (bundle / name).is_file():
            fail(f"Missing file in bundle: {name}")

    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("arch") != arch:
        fail(f"manifest arch {manifest.get('arch')} != expected {arch}")
    for rel, expected in manifest["sha256"].items():
        actual = sha256_of(bundle / rel)
        if actual != expected:
            fail(f"sha256 mismatch for {rel}: expected {expected}, got {actual}")
    if expected_dll_sha and sha256_of(bundle / "libmpv-2.dll") != expected_dll_sha:
        fail("DLL sha256 differs from pinned value")
    return manifest


def runtime_check_x64(dll_path: Path, expected_api_code: int) -> None:
    if sys.platform != "win32":
        fail("--runtime-check is only supported on Windows")
    # Run in a child process so Windows releases the loaded DLL mapping before
    # the temporary directory is removed.
    snippet = (
        "import ctypes, os, sys\n"
        "dll_dir = sys.argv[1]\n"
        "api_expected = int(sys.argv[2])\n"
        "os.add_dll_directory(dll_dir)\n"
        "lib = ctypes.CDLL(os.path.join(dll_dir, 'libmpv-2.dll'))\n"
        "lib.mpv_client_api_version.restype = ctypes.c_ulong\n"
        "lib.mpv_client_api_version.argtypes = []\n"
        "actual = lib.mpv_client_api_version()\n"
        "assert actual == api_expected, (hex(actual), hex(api_expected))\n"
        "lib.mpv_create.restype = ctypes.c_void_p\n"
        "lib.mpv_create.argtypes = []\n"
        "lib.mpv_destroy.argtypes = [ctypes.c_void_p]\n"
        "h = lib.mpv_create()\n"
        "assert h, 'mpv_create returned NULL'\n"
        "lib.mpv_destroy(ctypes.c_void_p(h))\n"
    )
    run_checked(
        [
            sys.executable,
            "-c",
            snippet,
            str(dll_path.parent),
            str(expected_api_code),
        ]
    )
    print(f"  ok: runtime load + mpv_client_api_version()=0x{expected_api_code:x} + mpv_create/destroy")


def build_package(arch: str, upstream_archive: Path, version: str, out_dir: Path, runtime_check: bool) -> Path:
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    target = lock["targets"].get(arch)
    if not target:
        fail(f"Unknown target arch {arch}")

    expected_up_sha = target["archiveSha256"].lower()
    actual_up_sha = sha256_of(upstream_archive)
    if actual_up_sha != expected_up_sha:
        fail(f"Upstream archive sha256 mismatch: expected {expected_up_sha}, got {actual_up_sha}")
    print(f"  ok: upstream archive sha256 verified ({actual_up_sha})")

    sevenz = find_7z()
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="libmpv-win-pkg-") as tmp:
        tmp_path = Path(tmp)
        ex = tmp_path / "upstream"
        extract_7z(sevenz, upstream_archive, ex)

        for header in REQUIRED_HEADERS:
            if not (ex / "include" / "mpv" / header).is_file():
                fail(f"Upstream archive missing include/mpv/{header}")
        for name in ("libmpv.dll.a", "libmpv-2.dll"):
            if not (ex / name).is_file():
                fail(f"Upstream archive missing {name}")

        dll = ex / "libmpv-2.dll"
        api_major, api_minor = read_client_api_version(ex / "include" / "mpv" / "client.h")
        api_version = f"{api_major}.{api_minor}"
        if compare_version(api_version, lock["minClientApiVersion"]) < 0:
            fail(f"client.h API {api_version} < required {lock['minClientApiVersion']}")

        machine, exports = parse_pe_exports_and_machine(dll)
        expected_machine = int(target["peMachine"], 16)
        if machine != expected_machine:
            fail(f"PE machine 0x{machine:04x} != expected 0x{expected_machine:04x}")
        missing_exports = [s for s in REQUIRED_EXPORTS if s not in exports]
        if missing_exports:
            fail(f"DLL missing required exports: {missing_exports}")

        mpv_version = find_mpv_version_string(dll)
        if mpv_version != lock["mpvVersion"]:
            fail(f"DLL mpvVersion {mpv_version} != pinned {lock['mpvVersion']}")
        short = lock["mpvCommit"][:9]
        if short not in mpv_version:
            fail(f"mpvVersion {mpv_version} does not contain commit prefix {short}")

        api_code = (api_major << 16) | api_minor
        if runtime_check:
            runtime_check_x64(dll, api_code)

        print(f"  ok: arch={arch} machine=0x{machine:04x} API={api_version} mpv={mpv_version} exports={len(exports)}")

        bundle = tmp_path / "bundle"
        (bundle / "include" / "mpv").mkdir(parents=True)
        for header in REQUIRED_HEADERS:
            shutil.copy2(ex / "include" / "mpv" / header, bundle / "include" / "mpv" / header)
        shutil.copy2(ex / "libmpv.dll.a", bundle / "libmpv.dll.a")
        shutil.copy2(dll, bundle / "libmpv-2.dll")

        hashes = {}
        for rel in sorted(
            [f"include/mpv/{h}" for h in REQUIRED_HEADERS] + ["libmpv-2.dll", "libmpv.dll.a"]
        ):
            hashes[rel] = sha256_of(bundle / rel)

        manifest = {
            "schemaVersion": 1,
            "platform": "windows",
            "arch": arch,
            "packageVersion": version,
            "clientApiVersion": api_version,
            "mpvVersion": mpv_version,
            "mpvCommit": lock["mpvCommit"],
            "features": lock["features"],
            "upstream": {
                "repo": lock["upstreamRepo"],
                "tag": lock["upstreamTag"],
                "asset": target["asset"],
                "archiveSha256": expected_up_sha,
            },
            "dllSha256": hashes["libmpv-2.dll"],
            "sha256": hashes,
        }
        (bundle / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        archive_name = f"libmpv-gpu-next-windows-{arch}-{version}.7z"
        out_archive = out_dir / archive_name
        if out_archive.exists():
            out_archive.unlink()
        run_checked(
            [
                sevenz,
                "a",
                "-t7z",
                "-mx=9",
                str(out_archive.resolve()),
                "include",
                "libmpv.dll.a",
                "libmpv-2.dll",
                "manifest.json",
                "-bso0",
                "-bsp0",
            ],
            cwd=bundle,
        )

        archive_sha = sha256_of(out_archive)
        (out_dir / f"{archive_name}.sha256").write_text(
            f"{archive_sha}  {archive_name}\n", encoding="ascii"
        )
        sidecar = dict(manifest)
        sidecar["archiveName"] = archive_name
        sidecar["archiveSha256"] = archive_sha
        (out_dir / f"{archive_name}.manifest.json").write_text(
            json.dumps(sidecar, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        # Round-trip verification: extract produced .7z into a fresh directory
        # with both 7-Zip and (when available) `cmake -E tar` to guarantee the
        # downstream CMake extraction path works.
        for mode in ("7z", "cmake-tar"):
            rt = tmp_path / f"roundtrip-{mode}"
            if mode == "7z":
                extract_7z(sevenz, out_archive, rt)
            else:
                cmake = shutil.which("cmake")
                if not cmake:
                    print("  skip: cmake not found, skipping cmake -E tar round-trip")
                    continue
                rt.mkdir(parents=True, exist_ok=True)
                run_checked([cmake, "-E", "tar", "xf", str(out_archive.resolve())], cwd=rt)
            m = verify_bundle_dir(rt, arch, manifest["dllSha256"])
            print(f"  ok: round-trip ({mode}) verified {len(m['sha256'])} file hashes")

    print(f"Done: {out_archive} ({archive_sha})")
    return out_archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="Verify upstream archive and build pinned .7z package")
    b.add_argument("--arch", required=True, choices=["x64", "arm64"])
    b.add_argument("--archive", required=True, type=Path, help="Path to upstream 7z")
    b.add_argument("--version", required=True, help="Package version label (e.g. 0.1.0)")
    b.add_argument("--out-dir", required=True, type=Path)
    b.add_argument("--runtime-check", action="store_true", help="Load DLL and call mpv_client_api_version (x64 on Windows)")
    args = parser.parse_args()

    if args.cmd == "build":
        build_package(
            args.arch,
            args.archive.resolve(),
            args.version,
            args.out_dir.resolve(),
            args.runtime_check,
        )


if __name__ == "__main__":
    main()

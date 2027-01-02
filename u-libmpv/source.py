"""Read the unified source pins; stage patched sources and verify their identity."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parent


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_pin() -> dict:
    pin = json.loads((ROOT / "source.json").read_text())
    assert pin["mpvVersion"].endswith("-g" + pin["mpvCommit"][:10])
    for component, patches in pin["patches"].items():
        for patch in patches:
            assert patch["file"].startswith("patches/")
            assert digest(ROOT / patch["file"]) == patch["sha256"], patch["file"]
    return pin


def read_tar_archive(path: Path, dest: Path) -> tuple[str, Path]:
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            if member.name.startswith("/") or ".." in Path(member.name).parts:
                raise SystemExit(f"unsafe source member: {member.name}")
            if member.issym() or member.islnk():
                raise SystemExit(f"source archive must not contain links: {member.name}")
        archive.extractall(dest, filter="tar")
    entries = list(dest.iterdir())
    if len(entries) != 1 or not entries[0].is_dir():
        raise SystemExit("mpv source archive must have one top-level directory")
    return digest(path), entries[0].resolve()


def apply_patches(source: Path, entries: list[dict]) -> None:
    # -N makes applying a second time or silently fuzzing a mismatched file fail.
    for patch in entries:
        patch_file = (ROOT / patch["file"]).resolve()
        assert patch_file.is_relative_to(ROOT)
        with patch_file.open("rb") as stream:
            subprocess.run(
                ["patch", "--batch", "--forward", "--fuzz=0", "-p1"],
                cwd=source, stdin=stream, check=True,
            )


def windows_exports_and_version(dll: Path, expected_machine: int) -> None:
    data = dll.read_bytes()
    assert data[:2] == b"MZ" and len(data) > 0x40
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[pe:pe + 4] == b"PE\0\0"
    machine, count, _, _, _, opt_size, _ = struct.unpack_from("<HHIIIHH", data, pe + 4)
    assert machine == expected_machine, (hex(machine), hex(expected_machine))
    opt = pe + 24
    assert struct.unpack_from("<H", data, opt)[0] == 0x20B
    rva, size = struct.unpack_from("<II", data, opt + 112)
    assert rva and size
    sections = []
    for i in range(count):
        _, vsize, vaddr, rsize, ptr = struct.unpack_from("<8sIIII", data, opt + opt_size + 40 * i)
        sections.append((vaddr, max(vsize, rsize), ptr))
    def offset(at: int) -> int:
        for addr, length, ptr in sections:
            if addr <= at < addr + length:
                return ptr + at - addr
        raise AssertionError(f"unmapped RVA {at:#x}")
    data_dirs = opt + 112
    export_dir_rva, export_dir_size = struct.unpack_from("<II", data, data_dirs)
    assert export_dir_rva == rva and export_dir_size == size and size >= 40
    base = offset(rva)
    names_count = struct.unpack_from("<I", data, base + 24)[0]
    names_rva = struct.unpack_from("<I", data, base + 32)[0]
    names = set()
    for i in range(names_count):
        at = struct.unpack_from("<I", data, offset(names_rva) + 4 * i)[0]
        start = offset(at)
        names.add(data[start:data.index(b"\0", start)].decode("ascii"))
    assert {"mpv_client_api_version", "mpv_create", "mpv_destroy", "mpv_render_context_create",
            "mpv_render_context_render"} <= names
    version = json.loads((ROOT / "source.json").read_text())["mpvVersion"].encode()
    assert version in data, version


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    extract = sub.add_parser("extract")
    extract.add_argument("out", type=Path)
    extract.add_argument("--component", choices=("mpv", "libplacebo"), default="mpv")
    verify = sub.add_parser("verify-pins")
    verify.add_argument("--tag")
    check = sub.add_parser("check")
    check.add_argument("--platform", choices=("macos", "linux", "windows"), default=None)
    check.add_argument("--arch", choices=("x64", "arm64", "arm64_x86_64"), default=None)
    check.add_argument("source", type=Path, help="bundle root or extracted bundle root")
    args = parser.parse_args()
    pin = read_pin()
    if args.command == "verify-pins":
        if args.tag is not None:
            assert args.tag == pin["releaseTag"], (args.tag, pin["releaseTag"])
        print(pin["releaseTag"], pin["mpvCommit"])
    elif args.command == "extract":
        actual, source = read_tar_archive(args.archive, args.out)
        mpv_component = args.component != "libplacebo"
        expected_name = f"mpv-{pin['mpvCommit']}" if mpv_component else f"libplacebo-v{pin['libplaceboVersion']}"
        expected_sha = pin["mpvSourceSha256"] if mpv_component else pin["libplaceboArchiveSha256"]
        assert source.name == expected_name, (source.name, expected_name)
        assert actual == expected_sha, (actual, expected_sha)
        apply_patches(source, pin["patches"][args.component])
        if mpv_component:
            # Meson's vcs_tag replaces @VERSION@ when the pinned source is built,
            # avoiding a stale UNKNOWN or archive-placeholder version in binaries.
            version_header = source / "common/version.h.in"
            version_template = version_header.read_text()
            assert version_template.count('"@VERSION@"') == 1
            version_header.write_text(version_template.replace(
                '"@VERSION@"', f'"{pin["mpvVersion"]}"'))
        print(f"prepared {source} from sha256 {actual}")
    elif args.command == "check":
        bundle = args.source
        assert args.platform and args.arch
        m = json.loads((bundle / "manifest.json").read_text())
        assert m["mpvCommit"] == pin["mpvCommit"] and m["mpvVersion"] == pin["mpvVersion"], m
        assert m["clientApiVersion"].split(".") >= pin["minimum"]["clientApi"].split(".")
        assert m["patches"] == pin["patches"], m["patches"]
        assert m["sha256"]["libmpv.so.2" if args.platform == "linux" else "libmpv-2.dll" if args.platform == "windows" else "Mpv"] == digest(
            bundle / ("lib/libmpv.so.2" if args.platform == "linux" else "libmpv-2.dll" if args.platform == "windows" else "Mpv.xcframework/macos-arm64_x86_64/Mpv.framework/Mpv"))
        if args.platform == "linux":
            so = (bundle / "lib/libmpv.so.2").read_bytes()
            assert so[:4] == b"\x7fELF" and so[4] == 2
            assert {little := struct.unpack_from("<H", so, 18)[0], big := struct.unpack_from(">H", so, 18)[0]}.intersection(
                {0x3E} if args.arch == "x64" else {0xB7}
            ) == ({0x3E} if args.arch == "x64" else {0xB7})
            assert m["architectures"] == ["x86_64" if args.arch == "x64" else "aarch64"]
        elif args.platform == "windows":
            windows_exports_and_version(bundle / "libmpv-2.dll", 0x8664 if args.arch == "x64" else 0xAA64)
            assert (bundle / "libmpv.dll.a").stat().st_size > 0
        else:
            assert m["architectures"] == ["arm64", "x86_64"]
            assert "gpu-next" in (bundle / "include/mpv/render.h").read_text()
        print(f"verified {args.platform} {args.arch} at {pin['mpvCommit']}")


if __name__ == "__main__":
    main()

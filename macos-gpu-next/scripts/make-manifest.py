#!/usr/bin/env python3
"""Write the build manifest for a libmpv gpu-next bundle from real artifacts.

Usage:
    make-manifest.py --bundle-dir DIR --versions-json FILE --versions-nix FILE \
        --min-os 11.0 --output DIR/manifest.json

The manifest records the fields the design requires:
  mpvCommit, clientApiVersion, ffmpegVersion, libplaceboVersion, features,
  architectures, minOS, sha256   (plus provenance: resolved dependency versions,
  upstream framework rev, build date, archive sha256).

Every version and checksum is read from the built artifacts (otool/vtool/
strings) or from the Nix-resolved versions JSON — never hand-filled.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def otool_D(path):
    out = run(["otool", "-D", path]).stdout.splitlines()
    if len(out) >= 2:
        return out[1].strip()
    return ""


def otool_L(path):
    out = run(["otool", "-L", path]).stdout.splitlines()
    return [l.strip().split(" (")[0].strip() for l in out[1:] if l.strip()]


def lipo_archs(path):
    out = run(["lipo", "-archs", path]).stdout.strip()
    return out.split() if out else []


def vtool_min_os(path):
    out = run(["vtool", "-show-build", path]).stdout
    m = re.search(r"minos\s+([0-9.]+)", out)
    if m:
        return m.group(1)
    m = re.search(r"version\s+([0-9.]+)", out)
    return m.group(1) if m else None


def find_framework_binaries(bundle_dir):
    """Yield (framework_name, binary_path) for every .framework slice binary."""
    for root, dirs, files in os.walk(bundle_dir):
        if root.endswith("/Versions/A"):
            fw = root.rsplit("/", 3)[-3]
            if fw.endswith(".framework"):
                name = fw[: -len(".framework")]
                p = os.path.join(root, name)
                if os.path.isfile(p) and not os.path.islink(p):
                    yield name, p


def read_client_api_version(mpv_bin):
    """Return (major, minor) from the binary's MPV_CLIENT_API_VERSION string.

    The header defines MPV_CLIENT_API_VERSION as MPV_MAKE_VERSION(2, 7), and
    mpv embeds "mpv client API version" log text. We instead read the client.h
    header bundled in the Mpv framework (authoritative for this build).
    """
    headers = os.path.join(os.path.dirname(mpv_bin), "Headers", "client.h")
    if not os.path.isfile(headers):
        return None
    text = open(headers, encoding="utf-8", errors="replace").read()
    m = re.search(r"#define\s+MPV_CLIENT_API_VERSION\s+MPV_MAKE_VERSION\((\d+),\s*(\d+)\)", text)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    return None


def read_mpv_commit_header(mpv_bin):
    headers = os.path.join(os.path.dirname(mpv_bin), "Headers", "client.h")
    if not os.path.isfile(headers):
        return None
    text = open(headers, encoding="utf-8", errors="replace").read()
    m = re.search(r"MPV_CLIENT_API_VERSION\s+MPV_MAKE_VERSION\((\d+),\s*(\d+)\)", text)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def read_strings_for_version(binary, pattern):
    out = run(["strings", binary]).stdout
    m = re.search(pattern, out)
    return m.group(1) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle-dir", required=True)
    ap.add_argument("--versions-json", required=True)
    ap.add_argument("--versions-nix", required=True)
    ap.add_argument("--min-os", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--set-archive-sha256", nargs=2, metavar=("ARCHIVE", "SHA256"),
                    help="record the finalized archive file name and sha256 in manifest.json")
    args = ap.parse_args()

    versions_json = json.load(open(args.versions_json))
    bundle = args.bundle_dir

    frameworks = {}
    archs = set()
    min_os_values = set()
    files_sha = {}
    for name, binpath in find_framework_binaries(bundle):
        a = lipo_archs(binpath)
        m = vtool_min_os(binpath)
        archs.update(a)
        if m:
            min_os_values.add(m)
        deps = otool_L(binpath)
        frameworks[name] = {
            "architectures": a,
            "minOS": m,
            "installName": otool_D(binpath),
            "dependencies": deps,
        }
        files_sha[os.path.relpath(binpath, bundle)] = sha256_file(binpath)

    # Locate Mpv binary for client API version.
    mpv_bin = next((p for n, p in find_framework_binaries(bundle) if n == "Mpv"), None)
    client_api = read_mpv_commit_header(mpv_bin) if mpv_bin else None

    # Feature checks from the actual binaries/headers.
    mpv_strings = run(["strings", mpv_bin]).stdout if mpv_bin else ""
    mpv_symbols = run(["nm", "-gU", mpv_bin]).stdout if mpv_bin else ""
    has_renderer_param = "MPV_RENDER_PARAM_RENDERER" in mpv_strings or "gpu-next" in mpv_strings or "mpv_render_context_create" in mpv_symbols
    features = {
        "gpuNext": "Mpv" in frameworks and any("Placebo" in d for d in frameworks.get("Mpv", {}).get("dependencies", [])),
        "libplaceboOpenGL": "Placebo" in frameworks,
        "openglRenderAPI": ("Mpv" in frameworks and any("OpenGL" in d for d in frameworks["Mpv"].get("dependencies", []))),
        "videToolbox": "Mpv" in frameworks and any("VideoToolbox" in d for d in frameworks["Mpv"].get("dependencies", [])),
        "rendererParam": has_renderer_param,
    }

    manifest = {
        "schemaVersion": 1,
        "bundle": os.path.basename(bundle),
        "generatedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mpvCommit": versions_json.get("mpvCommit"),
        "clientApiVersion": client_api,
        "ffmpegVersion": versions_json.get("ffmpeg"),
        "libplaceboVersion": versions_json.get("libplacebo"),
        "features": features,
        "architectures": sorted(archs),
        "minOS": max(min_os_values) if min_os_values else args.min_os,
        "dependencies": {
            "libass": versions_json.get("libass"),
            "freetype": versions_json.get("freetype"),
            "harfbuzz": versions_json.get("harfbuzz"),
            "fribidi": versions_json.get("fribidi"),
            "libpng": versions_json.get("libpng"),
            "libxml2": versions_json.get("libxml2"),
            "mbedtls": versions_json.get("mbedtls"),
            "dav1d": versions_json.get("dav1d"),
            "uchardet": versions_json.get("libuchardet"),
            "nixpkgs": versions_json.get("nixpkgs"),
            "upstreamLibmpvDarwinBuild": versions_json.get("upstreamLibmpvDarwinBuild"),
        },
        "frameworks": frameworks,
        "sha256": files_sha,
    }

    # The archive checksum is finalized after the archive has been packed
    # (see --set-archive-sha256); a bundle cannot contain its own tarball hash.
    manifest.pop("archive", None)

    if getattr(args, "set_archive_sha256", None):
        manifest["archive"] = {
            "file": os.path.basename(args.set_archive_sha256[0]),
            "sha256": args.set_archive_sha256[1],
        }
    with open(args.output, "w") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"manifest written: {args.output} ({len(frameworks)} frameworks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

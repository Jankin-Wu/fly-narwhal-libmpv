#!/usr/bin/env python3
"""Assemble macOS framework slices and XCFrameworks from a directory of arm64 dylibs.

Usage:
    build_xcframeworks.py --libs DIR --include-dir DIR --work DIR --min-os 11.0

Produces, under <work>:
    frameworks/<Name>.framework     (.framework bundles with @rpath install names)
    xcframeworks/<Name>.xcframework (arm64-only XCFrameworks, via xcodebuild)

The framework naming mirrors media-kit/libmpv-darwin-build: strip the .dylib
suffix, drop the trailing major-version component, drop the "lib" prefix, and
capitalize (libmpv.2.dylib -> Mpv, libavcodec.63.dylib -> Avcodec). Any
versioned alias dylib (foo.63.dylib and foo.dylib) collapses to a single
framework.
"""
import argparse
import os
import plistlib
import re
import shutil
import subprocess
import sys

INFO_PLIST_TEMPLATE = {
    "CFBundleExecutable": "{name}",
    "CFBundleIdentifier": "com.github.media-kit.{name}",
    "CFBundleShortVersionString": "1.0",
    "CFBundleVersion": "1.0",
    "LSMinimumSystemVersion": "{min_os}",
}

# Source dylib (basename) -> framework name. Mirrors upstream + expected new deps.
SPECIAL = {
    "libplacebo": "Placebo",
    "libuchardet": "Uchardet",
    "libmbedtls": "Mbedtls",
    "libmbedcrypto": "Mbedcrypto",
    "libmbedx509": "Mbedx509",
    "libpng16": "Png16",
    "libxml2": "Xml2",
}

# dylib names that carry the real library and their version globs, e.g.
# libavcodec.63.24.100.dylib: the "soname" is libavcodec.63.dylib.
DYLIB_RE = re.compile(r"^(lib[A-Za-z0-9_+-]+?)(\.\d+)?(\.\d+)?(\.\d+)?\.dylib$")


def framework_name(basename: str) -> str:
    stem = basename
    if stem.endswith(".dylib"):
        stem = stem[: -len(".dylib")]
    # Drop trailing numeric version components before consulting SPECIAL so
    # named dylibs such as libiconv.2.dylib hit the map too.
    stem = re.sub(r"(\.\d+)+$", "", stem)
    if stem in SPECIAL:
        return SPECIAL[stem]
    if stem.startswith("lib"):
        stem = stem[3:]
    if not stem:
        stem = basename
    return stem[0].upper() + stem[1:]


def run(cmd, check=True, capture=False):
    return subprocess.run(cmd, check=check, capture_output=capture, text=True)


def min_os_for(dylib: str) -> str:
    """Return the LC_BUILD_VERSION minos of the (arm64) dylib via vtool."""
    out = run(["vtool", "-show-build", dylib], capture=True).stdout
    m = re.search(r"minos\s+([0-9.]+)", out)
    if m:
        return m.group(1)
    m = re.search(r"version\s+([0-9.]+)", out)
    if m:
        return m.group(1)
    raise RuntimeError(f"unable to determine min OS for {dylib}")


def select_dylibs(libs_dir: str):
    """Pick, for each framework name, the canonical dylib file to bundle.

    Two libiconv ABIs are present in the closure and share the soname
    libiconv.2.dylib: Apple-compat 115 (iconv*) and GNU 1.19 (libiconv*).
    Keep them as separate frameworks (Iconv/Charset and Gnuiconv/Gnucharset);
    rewrite_deps routes each dependent by its original store path.
    """
    selected = {}
    seen_real = set()
    for fname in sorted(os.listdir(libs_dir)):
        if not fname.endswith(".dylib"):
            continue
        full = os.path.join(libs_dir, fname)
        if not os.path.isfile(full):
            continue
        real = os.path.realpath(full)
        if real in seen_real:
            continue
        seen_real.add(real)
        base = framework_name(fname)
        if fname == "libgnuiconv.2.dylib":
            name = "Gnuiconv"
        elif fname == "libgnucharset.1.dylib":
            name = "Gnucharset"
        elif fname == "libiconv115.2.dylib" or fname == "libiconv.2.dylib":
            name = "Iconv"
        elif fname == "libcharset115.1.dylib" or fname == "libcharset.1.dylib":
            name = "Charset"
        else:
            name = base
        prev = selected.get(name)
        if prev is None or (not re.search(r"\.\d+\.dylib$", os.path.basename(prev))
                            and re.search(r"\.\d+\.dylib$", fname)):
            selected[name] = full
    return selected


def rewrite_deps(dylib, name_by_file, framework_dir, bundled_names):
    """Rewrite @rpath/<dylib> and absolute /nix/store dylib references to
    framework @rpath paths for bundled dependencies. Non-bundled system
    libraries are left alone (the verifier rejects stray absolute paths)."""
    out = run(["otool", "-L", dylib], capture=True).stdout.splitlines()
    deps = []
    for line in out[1:]:
        dep = line.strip().split(" (")[0].strip()
        if dep.startswith("@rpath/") or dep.startswith("/nix/store/"):
            deps.append(dep)
    for dep in deps:
        base = os.path.basename(dep)
        if base in ("libiconv.2.dylib", "libgnuiconv.2.dylib", "libiconv115.2.dylib"):
            fw_name = "Gnuiconv" if ("libiconv-1.19" in dep or "libgnuiconv" in base or "libiconv-1.19" in dep) else "Iconv"
        elif base in ("libcharset.1.dylib", "libgnucharset.1.dylib", "libcharset115.1.dylib"):
            fw_name = "Gnucharset" if ("libiconv-1.19" in dep or "libgnucharset" in base) else "Charset"
        else:
            fw_name = name_by_file.get(base) or framework_name(base)
        if fw_name not in bundled_names:
            if base.startswith("libSystem") or base.startswith("libc++"):
                new_dep = f"/usr/lib/{base}"
                run(["install_name_tool", "-change", dep, new_dep, dylib], check=False)
            continue
        new_dep = f"@rpath/{fw_name}.framework/Versions/A/{fw_name}"
        run(["install_name_tool", "-change", dep, new_dep, dylib], check=False)


def build_framework(name, dylib, include_dir, frameworks_root, min_os):
    fw_dir = os.path.join(frameworks_root, f"{name}.framework")
    versions_a = os.path.join(fw_dir, "Versions", "A")
    os.makedirs(os.path.join(versions_a, "Resources"), exist_ok=True)

    target = os.path.join(versions_a, name)
    shutil.copyfile(dylib, target)
    os.chmod(target, 0o755)

    # Set the dylib's own id to the framework path.
    run(["install_name_tool", "-id", f"@rpath/{name}.framework/Versions/A/{name}", target])

    # Info.plist with the slice's real minimum OS.
    plist = {
        "CFBundleExecutable": name,
        "CFBundleIdentifier": f"com.github.media-kit.{name}",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1.0",
        "LSMinimumSystemVersion": min_os,
    }
    with open(os.path.join(versions_a, "Resources", "Info.plist"), "wb") as f:
        plistlib.dump(plist, f)

    # Symlinks per framework anatomy.
    os.symlink("A", os.path.join(fw_dir, "Versions", "Current"))
    os.symlink(f"Versions/Current/{name}", os.path.join(fw_dir, name))
    os.symlink("Versions/Current/Resources", os.path.join(fw_dir, "Resources"))

    # Mpv gets headers + module map so it can be imported as a Swift module.
    if name == "Mpv":
        hdr_dir = os.path.join(versions_a, "Headers")
        mod_dir = os.path.join(versions_a, "Modules")
        os.makedirs(hdr_dir, exist_ok=True)
        os.makedirs(mod_dir, exist_ok=True)
        for h in sorted(os.listdir(include_dir)):
            if h.endswith(".h"):
                shutil.copyfile(os.path.join(include_dir, h), os.path.join(hdr_dir, h))
        umbrella = os.path.join(hdr_dir, "Mpv.h")
        with open(umbrella, "w") as f:
            for h in sorted(os.listdir(include_dir)):
                if h.endswith(".h"):
                    f.write(f'#import "{h}"\n')
        with open(os.path.join(mod_dir, "module.modulemap"), "w") as f:
            f.write(
                'framework module Mpv {\n'
                '  umbrella header "Mpv.h"\n'
                '  export *\n'
                '  module * { export * }\n'
                '}\n'
            )
        os.symlink("Versions/Current/Headers", os.path.join(fw_dir, "Headers"))
        os.symlink("Versions/Current/Modules", os.path.join(fw_dir, "Modules"))

    # dyld rejects an ad-hoc framework binary whose embedded signature does
    # not match its bundle layout with SIGKILL (Code Signature Invalid); sign
    # the assembled bundle after all install_name_tool edits and Info.plist.
    run(["codesign", "--force", "--sign", "-", "--preserve-metadata=identifier,entitlements", fw_dir])

    return fw_dir


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--libs", required=True)
    ap.add_argument("--include-dir", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--min-os", default="11.0")
    args = ap.parse_args()

    selected = select_dylibs(args.libs)
    if not selected:
        print("error: no dylibs found in", args.libs, file=sys.stderr)
        return 1

    # Map dylib basename (and version-less basename) -> framework name so
    # dependency rewrites resolve @rpath/<soname>.dylib references.
    name_by_file = {}
    for fname in os.listdir(args.libs):
        if fname.endswith(".dylib"):
            name_by_file[fname] = framework_name(fname)
            stem = fname[: -len(".dylib")]
            name_by_file[stem + ".dylib"] = framework_name(fname)

    frameworks_root = os.path.join(args.work, "frameworks")
    xcf_root = os.path.join(args.work, "xcframeworks")
    os.makedirs(frameworks_root, exist_ok=True)
    os.makedirs(xcf_root, exist_ok=True)

    built_frameworks = []
    bundled_names = set(selected.keys())
    for name, dylib in sorted(selected.items()):
        # Rewrite dependency references before moving into the framework.
        rewrite_deps(dylib, name_by_file, frameworks_root, bundled_names)
        slice_min_os = min_os_for(dylib)
        fw_dir = build_framework(name, dylib, args.include_dir, frameworks_root, slice_min_os)
        built_frameworks.append(fw_dir)
        print(f"  framework {name} (minos {slice_min_os})")

    for fw_dir in built_frameworks:
        name = os.path.basename(fw_dir).replace(".framework", "")
        xcf = os.path.join(xcf_root, f"{name}.xcframework")
        if os.path.exists(xcf):
            shutil.rmtree(xcf)
        run(["xcodebuild", "-create-xcframework", "-framework", fw_dir, "-output", xcf],
            capture=True)
        print(f"  xcframework {name}")

    return 0


if __name__ == "__main__":
    sys.exit(main())

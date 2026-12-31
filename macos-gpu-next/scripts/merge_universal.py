#!/usr/bin/env python3
"""Merge arm64 and x86_64 single-slice XCFramework directories into universal ones.

Usage:
    merge_universal.py --arm64-xcf DIR --x86-xcf DIR --out DIR

For each <Name>.xcframework present in both inputs, produces:
    <out>/<Name>.xcframework/Info.plist
    <out>/<Name>.xcframework/macos-arm64_x86_64/<Name>.framework/...
where the Mach-O binary is the lipo product of both slices and all headers,
module maps and resources come from the arm64 build. Binaries are re-signed
ad-hoc after lipo so codesign metadata stays consistent.
"""
import argparse
import glob
import os
import plistlib
import shutil
import subprocess
import sys

SLICE_DIR = "macos-arm64_x86_64"


def run(cmd):
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm64-xcf", required=True)
    ap.add_argument("--x86-xcf", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    arm_set = {os.path.basename(p) for p in glob.glob(os.path.join(args.arm64_xcf, "*.xcframework"))}
    x86_set = {os.path.basename(p) for p in glob.glob(os.path.join(args.x86_xcf, "*.xcframework"))}
    if not arm_set:
        print(f"error: no xcframeworks in {args.arm64_xcf}", file=sys.stderr)
        return 1
    if arm_set != x86_set:
        print(f"error: xcframework set mismatch: arm-only={arm_set - x86_set}, x86-only={x86_set - arm_set}", file=sys.stderr)
        return 1

    os.makedirs(args.out, exist_ok=True)
    for xcf_name in sorted(arm_set):
        arm_xcf = os.path.join(args.arm64_xcf, xcf_name)
        x86_xcf = os.path.join(args.x86_xcf, xcf_name)
        arm_info = plistlib.load(open(os.path.join(arm_xcf, "Info.plist"), "rb"))
        x86_info = plistlib.load(open(os.path.join(x86_xcf, "Info.plist"), "rb"))
        arm_lib = arm_info["AvailableLibraries"][0]
        x86_lib = x86_info["AvailableLibraries"][0]

        arm_fw_rel = arm_lib["LibraryPath"]
        arm_bin_rel = arm_lib["BinaryPath"]
        arm_fw_dir = os.path.join(arm_xcf, arm_lib["LibraryIdentifier"], arm_fw_rel)
        arm_bin = os.path.join(arm_xcf, arm_lib["LibraryIdentifier"], arm_bin_rel)
        x86_bin = os.path.join(x86_xcf, x86_lib["LibraryIdentifier"], arm_bin_rel)

        out_xcf = os.path.join(args.out, xcf_name)
        os.makedirs(os.path.join(out_xcf, SLICE_DIR), exist_ok=True)
        dst_fw = os.path.join(out_xcf, SLICE_DIR, arm_fw_rel)
        shutil.copytree(arm_fw_dir, dst_fw, symlinks=True)
        dst_bin = os.path.join(out_xcf, SLICE_DIR, arm_bin_rel)

        run(["lipo", "-create", arm_bin, x86_bin, "-output", dst_bin])
        run(["codesign", "--force", "--sign", "-", "--preserve-metadata=identifier,entitlements", dst_fw])

        plist = {
            "CFBundlePackageType": "XFWK",
            "XCFrameworkFormatVersion": "1.0",
            "AvailableLibraries": [{
                "BinaryPath": arm_bin_rel,
                "LibraryIdentifier": SLICE_DIR,
                "LibraryPath": arm_fw_rel,
                "SupportedArchitectures": ["arm64", "x86_64"],
                "SupportedPlatform": "macos",
            }],
        }
        with open(os.path.join(out_xcf, "Info.plist"), "wb") as f:
            plistlib.dump(plist, f)

    print(f"Merged {len(arm_set)} universal xcframeworks into {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

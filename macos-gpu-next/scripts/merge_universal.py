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
import struct

SLICE_DIR = "macos-arm64_x86_64"



def fix_chained_fixups_seg_count(path):
    """Sync dyld_chained_fixups_header.seg_count with actual LC_SEGMENT_64 count.

    Nix's cctools/install_name_tool occasionally drops an empty __DATA segment
    without decrementing seg_count, which Xcode's ld rejects with
    'chained fixups, seg_count exceeds number of segments'. Extra entries are
    trailing zero offsets, so truncating seg_count is safe. Run before codesign.
    """
    data = bytearray(open(path, "rb").read())
    magic_be = struct.unpack_from(">I", data, 0)[0]
    if magic_be in (0xCAFEBABE, 0xCAFEBABF):
        nfat = struct.unpack_from(">I", data, 4)[0]
        slices = []
        for i in range(nfat):
            base, size = (8 + i * 20, None)
            if magic_be == 0xCAFEBABF:
                off, size = struct.unpack_from(">QQ", data, 8 + i * 32 + 8)
            else:
                off, size = struct.unpack_from(">II", data, 8 + i * 20 + 8)
            slices.append((off, size))
    else:
        slices = [(0, len(data))]

    changed = False
    for off, size in slices:
        ncmds = struct.unpack_from("<I", data, off + 16)[0]
        p = off + 32
        seg_count = 0
        fixups_off = None
        for _ in range(ncmds):
            cmd, csz = struct.unpack_from("<II", data, p)
            if cmd == 0x19:  # LC_SEGMENT_64
                seg_count += 1
            elif (cmd & 0xFFFF) == 0x34:  # LC_DYLD_CHAINED_FIXUPS
                fixups_off = struct.unpack_from("<I", data, p + 8)[0]
            p += csz
        if fixups_off is None:
            continue
        fbase = off + fixups_off
        starts_off = struct.unpack_from("<I", data, fbase + 4)[0]
        sc_pos = fbase + starts_off
        old = struct.unpack_from("<I", data, sc_pos)[0]
        if old != seg_count:
            struct.pack_into("<I", data, sc_pos, seg_count)
            print(f"  fixed chained fixups seg_count {old}->{seg_count} in {os.path.basename(path)} (slice @{off})")
            changed = True
    if changed:
        with open(path, "wb") as f:
            f.write(data)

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
        fix_chained_fixups_seg_count(dst_bin)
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

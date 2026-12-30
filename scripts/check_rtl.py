"""Elaborate the public RTL entry points in their own source directories."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

# Each tuple is (top module, extra arguments, source globs). Do not mix core
# libraries. For example, the JPEG and NPU projects both define axil_regs.
CORES = {
    "camera-isp-3a": ("camera_isp_csi2_top", [], ["rtl/*.sv"]),
    "ccl-blob-dv": ("ccl_top", [], ["rtl/*.sv"]),
    "census-sgm-stereo": ("stereo_top", ["rtl/lint_waivers.vlt"], ["rtl/*.sv"]),
    "dtof-depth-engine": ("dtof_top", [], ["rtl/*.sv"]),
    "fast-brief-engine": ("fbe_top_v3", [], ["rtl/*.sv"]),
    "aruco-exact": ("aruco_frontend", [], ["rtl/*.v"]),
    "haar-exact": ("haar_top", ["-Irtl/gen"], ["rtl/*.sv"]),
    "tflite-exact-npu": ("npu_top", ["-DNPU_ARRAY_VARIANT=1"], ["rtl/*.sv"]),
    "streamdet": ("streamdet_top", ["tb/cocotb/conv/conv_lint.vlt"],
                  ["rtl/generated/F4/streamdet_top.sv", "rtl/sd_*.sv"]),
    "jpeg-exact": ("jpeg_enc_top", [], ["rtl/*.sv"]),
    "h264-intra-rtl": ("h264_enc_top", [], ["rtl/*.sv"]),
}


EXTRA_TOPS = {
    "ccl-blob-dv": [
        ("ccl_top_rc", [], ["rtl/*.sv"]),
        ("rimg_top", [], ["rtl/*.sv", "rtl/v2/*.sv", "rtl/v2/rom_32x1024/*.sv"]),
        ("rle_top", [], ["rtl/*.sv", "rtl/rle/*.sv"]),
    ],
    "jpeg-exact": [("jpeg_dec_top", ["-Irtl/gen"], ["rtl/*.sv", "rtl/dec/*.sv"])],
}


def targets(name):
    return [CORES[name], *EXTRA_TOPS.get(name, [])]


def sources(directory, patterns):
    files = []
    for pattern in patterns:
        matches = sorted(directory.glob(pattern))
        if not matches:
            raise FileNotFoundError(f"missing source {directory.name}/{pattern}")
        files.extend(str(file.relative_to(directory)) for file in matches)
    return files


def lint(name):
    directory = ROOT / "cores" / name
    if name == "h264-intra-rtl":
        # Use the original pinned, checksum-verified FFmpeg table generator.
        subprocess.run(["make", "tables", f"PY={sys.executable}"], cwd=directory, check=True)
    for top, extra, patterns in targets(name):
        print(f"Checking {name} ({top})", flush=True)
        cmd = ["verilator", "--lint-only", "-Irtl", "--top-module", top, *extra]
        subprocess.run(cmd + sources(directory, patterns), cwd=directory, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cores", nargs="*", help="core directory names, default all")
    parser.add_argument("--list", action="store_true", help="show core names and tops")
    args = parser.parse_args()
    names = args.cores or list(CORES)
    unknown = set(names) - CORES.keys()
    if unknown:
        parser.error("unknown core(s): " + ", ".join(sorted(unknown)))
    if args.list:
        for name in names:
            print(f"{name:24}", ", ".join(t[0] for t in targets(name)))
        return 0
    if not shutil.which("verilator"):
        parser.error("install Verilator 5 first (tested with 5.020)")
    subprocess.run(["verilator", "--version"], check=True)
    failures = []
    for name in names:
        try:
            lint(name)
        except (OSError, subprocess.CalledProcessError) as exc:
            failures.append(name)
            print(f"FAIL {name}: {exc}", file=sys.stderr)
    print(f"Verilator: {len(names)-len(failures)}/{len(names)} cores passed")
    if failures:
        print("Failed: " + ", ".join(failures), file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())

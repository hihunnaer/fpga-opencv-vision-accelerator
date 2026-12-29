"""Build the portable Sobel runner and self-checking testbench with a C++17 compiler."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "build", help="binary directory")
    parser.add_argument("--cxx", default=os.environ.get("CXX"), help="C++ compiler executable")
    args = parser.parse_args()
    compiler = args.cxx or shutil.which("g++") or shutil.which("clang++") or shutil.which("cl")
    if not compiler:
        parser.error("install g++, clang++ or MSVC, or specify --cxx")
    msvc = Path(compiler).stem.lower() in {"cl", "clang-cl"}
    suffix = ".exe" if os.name == "nt" else ""
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    for name, source in [("sobel_host", "host/main.cpp"), ("sobel_tb", "tb/sobel_tb.cpp")]:
        binary = output / (name + suffix)
        sources = [str(ROOT / "src/sobel.cpp"), str(ROOT / source)]
        if msvc:
            flags = ["/nologo", "/std:c++17", "/O2", "/EHsc", "/DSOBEL_HOST", f"/Fe:{binary}"]
        else:
            flags = ["-std=c++17", "-O2", "-DSOBEL_HOST", "-o", str(binary)]
        try:
            subprocess.run([compiler, *flags, *sources], cwd=output, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"Cannot build {name}: {exc}", file=sys.stderr)
            return 1
        print(f"Built {binary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

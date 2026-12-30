"""Run the FPGA vision platform's testbenches and reference models."""
import argparse
import json
import subprocess
from . import WORKLOADS, run


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["list", "all", *WORKLOADS])
    p.add_argument("--input", help="inspection image, 3..1024 on either axis")
    p.add_argument("--threshold", type=int, default=127)
    p.add_argument("--min-area", type=int, default=10)
    p.add_argument("--pair", nargs=2, metavar=("REFERENCE", "TEST"), help="256x256 PCB pair")
    a = p.parse_args()
    if a.action in {"list", "all"} and (a.input or a.pair or a.threshold != 127 or a.min_area != 10):
        p.error("select inspection or detection for custom data")
    if a.action == "list":
        for name, description in WORKLOADS.items():
            print(f"{name:14}{description}")
        return
    for name in WORKLOADS if a.action == "all" else [a.action]:
        try:
            report = run(name, image=a.input, threshold=a.threshold, min_area=a.min_area, pair=a.pair)
        except (OSError, ValueError, subprocess.CalledProcessError) as err:
            p.error(str(err))
        print(f"{name} passed", json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()

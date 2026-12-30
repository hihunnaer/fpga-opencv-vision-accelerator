"""Public host API for running checked platform workloads from a source checkout."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WORKLOADS = {
    "inspection": "Sobel and connected component records",
    "localization": "Bayer camera, FAST/BRIEF and frame matching",
    "depth": "Rectification, disparity, near-object boxes and depth fusion",
    "detection": "StreamDet PCB defect inference",
    "compression": "ISP, baseline JPEG and H.264 reference encoder",
}


def metrics(name):
    """Load results from a completed workload. Fail on missing/incomplete records."""
    if name not in WORKLOADS:
        raise ValueError(f"unknown workload {name}")
    report = json.loads((ROOT / "build" / name / "metrics.json").read_text())
    if not isinstance(report, dict):
        raise ValueError(f"expected a JSON object for {name} metrics")
    for k in ("cycles", "frames", "width", "height"):
        if type(report.get(k)) is not int or report[k] <= 0:
            raise ValueError(f"invalid {name} metric {k}")
    return report


def run(name, *, image=None, threshold=127, min_area=10, pair=None):
    """Build, simulate and check one pipeline, returning its measured RTL counters."""
    if name not in WORKLOADS:
        raise ValueError(f"unknown workload {name}")
    if type(threshold) is not int or type(min_area) is not int:
        raise ValueError("threshold and min_area must be integers")
    if name != "inspection" and (image is not None or threshold != 127 or min_area != 10):
        raise ValueError("image, threshold and min_area require inspection")
    if name != "detection" and pair is not None:
        raise ValueError("pair requires detection")
    command = ["bash", f"pipelines/{name}/test.sh"]
    if name == "inspection":
        if not 0 <= threshold <= 255 or not 1 <= min_area <= 1024**2:
            raise ValueError("threshold must be 0..255 and min_area 1..1048576")
        command += ["--threshold", str(threshold), "--min-area", str(min_area)]
        if image is not None:
            command += ["--input", str(Path(image).resolve())]
    if name == "detection":
        command = [sys.executable, "pipelines/detection/run.py"]
        if pair is not None:
            if (not isinstance(pair, (list, tuple)) or len(pair) != 2 or
                    not all(isinstance(p, (str, os.PathLike)) for p in pair)):
                raise ValueError("pair must contain reference and test paths")
            command.extend(["--pair", *(str(Path(p).resolve()) for p in pair)])
    # Bash entry points call python3. Keep the invoking venv even when the
    # caller used .venv/bin/python directly, without activating it in a shell.
    env = os.environ.copy()
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", os.defpath)
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    return metrics(name)

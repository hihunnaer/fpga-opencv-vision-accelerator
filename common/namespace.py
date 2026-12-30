"""Build namespaced RTL source sets without modifying the individual projects."""
import argparse
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PREFIX = {
    "camera-isp-3a": "isp", "ccl-blob-dv": "ccl", "census-sgm-stereo": "stereo",
    "fast-brief-engine": "fbe", "jpeg-exact": "jpeg", "tflite-exact-npu": "npu",
    "dtof-depth-engine": "dtof", "aruco-exact": "aruco", "haar-exact": "haar",
    "h264-intra-rtl": "avc", "streamdet": "sd",
}
SHARED = {"axil_regs", "frame_guard", "pnr_wrapper", "sdp_ram"}
TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|[a-zA-Z_$][\w$]*', re.S)


def rewrite(text, prefix):
    def token(match):
        name = match.group()
        return f"{prefix}_{name}" if name in SHARED or (prefix, name) == ("dtof", "ccl_pnr_wrapper") else name
    return TOKEN.sub(token, text)


def stage(name, out):
    source = ROOT / "cores" / name / "rtl"
    target = (out / name).resolve()
    if target.is_relative_to((ROOT / "cores").resolve()):
        raise ValueError("build outside the original cores directory")
    for f in sorted(source.rglob("*")):
        if f.suffix not in (".v", ".sv", ".vh", ".svh", ".vlt") or not f.is_file():
            continue
        dest = target / f.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = rewrite(f.read_text(), PREFIX[name])
        if not dest.exists() or dest.read_text() != content:
            dest.write_text(content)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("cores", nargs="+", choices=PREFIX)
    args = cli.parse_args()
    for core in args.cores:
        stage(core, args.out)

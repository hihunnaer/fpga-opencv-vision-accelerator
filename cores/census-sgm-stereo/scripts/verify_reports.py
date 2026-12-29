"""Validate the archived evidence without rerunning or rewriting any reports."""
import argparse
import hashlib
import json
from pathlib import Path

from rtl_hash import rtl_sha256

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"


def read(name):
    return json.loads((REPORTS / name).read_text(encoding="utf-8"))


def check(ok, message):
    if not ok:
        raise SystemExit(f"Report error: {message}")


def verify_ppa(digest):
    ppa = read("ppa.json")
    check(ppa["rtl_sha256_all_runs"] == digest, "P&R hash differs from RTL")
    for name, target in (("D64_P4", 20), ("D64_P4_rect", 20), ("D64_P4_ii2", 50)):
        runs = ppa["details"][name]["runs"]
        check(sorted(r["seed"] for r in runs) == [1, 2, 3], f"{name} expects seeds 1, 2, 3")
        for r in runs:
            path = f"pnr/gate_{name}_s{r['seed']}.result.json"
            seed = read(path)
            check(all(seed[k] == r[k] for k in ("rtl_sha256", "fmax_mhz", "seed", "freq", "mode", "rc")),
                  f"{path} differs from ppa.json")
            check(r["rtl_sha256"] == digest and r["gate_valid"] and r["mode"] == "gate"
                  and r["rc"] == 0 and r["fmax_mhz"] >= r["freq"] >= target, f"failed gate in {path}")
    print("Archived P&R matches the RTL and all nine required timing runs passed.")


def verify_release(digest):
    summary = read("summary.json")
    check(summary["rtl_sha256"] == digest and not summary["stale_reports"], "stale summary")
    gates = summary["gates"]
    check(len(gates) == 53 and summary["all_pass"] and all(gates.values()), "expected 53 passing gates")
    check(summary["ppa"] == read("ppa.json")["rows"], "P&R differs from summary")
    formal = read("formal.json")
    check(formal == summary["formal"], "formal results differ from summary")
    for folder in ("rtl", "formal"):
        for name, expected in formal[f"{folder}_files_sha256"].items():
            digest_on_disk = hashlib.sha256((ROOT / folder / name).read_bytes()).hexdigest()
            check(digest_on_disk == expected, f"{folder}/{name} differs from the proof input")
    count = 0
    for name, result in summary.items():
        if isinstance(result, dict) and "pixels_checked" in result:
            check(result == read(f"sim/{name}.json")["summary"], f"{name} differs from summary")
            check(result["rtl_sha256"] == digest and result["all_pass"], f"{name} failed or stale")
            count += 1
    check(count == 25, "expected 25 simulation suites")
    print(f"Verified archived release: 53/53 gates, {count} simulation summaries and proof inputs.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ppa-only", action="store_true", help="verify P&R before reusing its measurements")
    args = parser.parse_args()
    rtl = rtl_sha256()
    verify_ppa(rtl)
    if not args.ppa_only:
        verify_release(rtl)

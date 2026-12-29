"""Tiny helper: every check writes reports/gates/<name>.json via write_gate()."""
import json, os, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYN_ONLY_FLAG = os.path.join(ROOT, "build", "data", "SYNTHETIC_ONLY")


def synthetic_only():
    """True iff `make data` ran without data/ext (it then writes build/data/SYNTHETIC_ONLY).
    Gates that need real data may only be waived in that case, and must say so in their note;
    real data missing *without* the flag is a failure (review round 1, F3)."""
    return os.path.exists(SYN_ONLY_FLAG)


def write_gate(name, passed, metrics=None, note=""):
    d = os.path.join(ROOT, "reports", "gates"); os.makedirs(d, exist_ok=True)
    rec = dict(gate=name, passed=bool(passed), metrics=metrics or {}, note=note,
               time=time.strftime("%Y-%m-%dT%H:%M:%S"))
    with open(os.path.join(d, name + ".json"), "w") as f:
        json.dump(rec, f, indent=1, default=int)
    print(f"[gate] {name}: {'PASS' if passed else 'FAIL'} {note}")
    return passed

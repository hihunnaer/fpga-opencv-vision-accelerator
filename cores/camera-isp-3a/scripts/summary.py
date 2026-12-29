"""Aggregate reports/gates/*.json into reports/summary.json; exit 1 on any failure
or if an expected gate is missing."""
import glob, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED = [l.strip() for l in open(os.path.join(ROOT, "scripts", "expected_gates.txt")) if l.strip() and not l.startswith("#")]
gates = {}
for p in sorted(glob.glob(os.path.join(ROOT, "reports", "gates", "*.json"))):
    g = json.load(open(p)); gates[g["gate"]] = g
missing = [e for e in EXPECTED if e not in gates]
failed = [k for k, g in gates.items() if not g["passed"]]
synthetic_only = os.path.exists(os.path.join(ROOT, "build", "data", "SYNTHETIC_ONLY"))
summ = dict(all_passed=not missing and not failed, synthetic_only=synthetic_only,
            n_gates=len(gates), failed=failed, missing=missing, gates=gates)
json.dump(summ, open(os.path.join(ROOT, "reports", "summary.json"), "w"), indent=1)
for k, g in gates.items():
    print(f"{'PASS' if g['passed'] else 'FAIL'}  {k}  {g.get('note','')}")
for m in missing: print(f"MISSING  {m}")
if synthetic_only:
    print("NOTE: SYNTHETIC-ONLY run (no real sensor RAW): real-capture checks were waived")
print(("ALL PASSED" + (" (synthetic-only)" if synthetic_only else "")) if summ["all_passed"] else "FAILURES")
sys.exit(0 if summ["all_passed"] else 1)

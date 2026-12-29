#!/usr/bin/env python3
"""make fuzz: run scripts/fuzz.py for N seeds in parallel; writes reports/fuzz.json."""
import json, os, subprocess, sys
from multiprocessing.pool import ThreadPool
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
N = int(sys.argv[1]) if len(sys.argv) > 1 else 100
def one(seed):
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'fuzz.py'), str(seed), '12'],
                       capture_output=True, text=True, timeout=3600)
    return seed, p.returncode, (p.stdout.strip().splitlines() or [''])[-1][:400]
with ThreadPool(4) as pool:
    res = pool.map(one, range(1, N + 1))
fails = [r for r in res if r[1] != 0]
out = dict(seeds=N, segments_per_seed=12, passed=N - len(fails), failures=[dict(seed=s, rc=rc, last=l) for s, rc, l in fails])
json.dump(out, open(os.path.join(ROOT, 'reports', 'fuzz.json'), 'w'), indent=1)
print(f"fuzz: {N - len(fails)}/{N} seeds pass (12 segments each)")
sys.exit(1 if fails else 0)

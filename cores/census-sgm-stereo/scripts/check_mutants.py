"""Fast pre-check (part of `make lint`): every planted-bug target still exists in the current RTL.
Runs before the long steps, so an RTL edit cannot invalidate the mutation test hours later."""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from scripts import mutation_rect, mutation_test  # noqa: E402

bad = []
for mod, exact in ((mutation_test, False), (mutation_rect, True)):
    for m in mod.MUTANTS:
        n = open(os.path.join(ROOT, "rtl", m[1])).read().count(m[2])
        if n == 0 or (exact and n != 1):
            bad.append((m[0], m[1], n))
print("mutation targets:", "all present" if not bad else f"STALE {bad}")
sys.exit(1 if bad else 0)

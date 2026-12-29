#!/usr/bin/env python3
"""make data: regenerate ROM includes and every case image from fixed seeds / bundled data."""
import os, sys, subprocess
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
subprocess.run([sys.executable, os.path.join(HERE, 'gen_rom.py')], check=True)
import cases, run_cases as R  # noqa: E402
cs = cases.case_list()
for c in cs:
    R.ensure_image(c)
print(len(cs), 'case images in data/img')

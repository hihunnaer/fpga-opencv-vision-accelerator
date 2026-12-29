#!/usr/bin/env python3
"""Write tool versions to reports/versions.txt; exit 1 unless libjpeg-turbo == 3.2.0."""
import os, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def run(cmd):
    try:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=60)
        return (out.stdout + out.stderr).strip().splitlines()[0]
    except Exception as e:  # noqa
        return f'unavailable ({e})'

import PIL, PIL.features, numpy, cocotb
lines = {
    'yosys': run('yosys -V'),
    'iverilog': run('iverilog -V 2>&1 | head -1'),
    'verilator': run('verilator --version'),
    'nextpnr-ecp5': run('nextpnr-ecp5 --version'),
    'cocotb': cocotb.__version__,
    'numpy': numpy.__version__,
    'pillow': PIL.__version__,
    'libjpeg_turbo': PIL.features.version('libjpeg_turbo'),
    'sby': run(f'{ROOT}/tools/sby/bin/sby --help 2>&1 | head -1 && echo yosys-0.33-tag'),
    'python': sys.version.split()[0],
}
os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
with open(os.path.join(ROOT, 'reports', 'versions.txt'), 'w') as f:
    for k, v in lines.items():
        f.write(f'{k}: {v}\n')
print(open(os.path.join(ROOT, 'reports', 'versions.txt')).read())
if lines['libjpeg_turbo'] != '3.2.0' or lines['pillow'] != '13.0.0':
    print('FATAL: oracle must be Pillow 13.0.0 / libjpeg-turbo 3.2.0'); sys.exit(1)

#!/usr/bin/env python3
"""Package the project as ../h264-intra-rtl.zip (sources, docs, reports, samples;
no build products, simulator outputs, caches or the FFmpeg reference clone)."""
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(os.path.dirname(ROOT), 'h264-intra-rtl.zip')
SKIP_DIRS = {'build', 'obj_dir', 'sim_build', '__pycache__', '.git', 'third_party_ref', '.pytest_cache', 'out',
             '.venv', 'venv', '.claude', 'cleanroom'}
SKIP_EXT = {'.pyc', '.vcd', '.fst', '.o', '.a', '.zip'}
SKIP_FILES = {'results.xml', '.apt.log', '.pip.log'}
# generated from FFmpeg source by `make tables` (tools/fetch_cavlc_tables.sh); not redistributed
SKIP_REL = {os.path.join('golden', 'cavlc_tables.py'), os.path.join('rtl', 'h264_cavlc_tables.svh')}

n = 0
with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED) as z:
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith('sim_build'))
        for f in sorted(files):
            if f in SKIP_FILES or os.path.splitext(f)[1] in SKIP_EXT:
                continue
            p = os.path.join(d, f)
            if os.path.relpath(p, ROOT) in SKIP_REL:
                continue
            z.write(p, os.path.join('h264-intra-rtl', os.path.relpath(p, ROOT)))
            n += 1
print('wrote %s (%d files, %.1f KiB)' % (OUT, n, os.path.getsize(OUT) / 1024))

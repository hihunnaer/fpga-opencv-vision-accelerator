#!/usr/bin/env python3
"""Print selected signals of a (yosys sat -dump_vcd) counterexample per time step.
usage: scripts/vcd_dump.py file.vcd sig1 sig2 ...   (names without the leading backslash; 'dut.x' allowed)"""
import re
import sys

path, want = sys.argv[1], sys.argv[2:]
ids, vals, rows, t = {}, {}, {}, None
for line in open(path):
    line = line.strip()
    m = re.match(r'\$var \S+ (\d+) (\S+) \\?(.+?) \$end', line)
    if m:
        name = m.group(3).replace(' ', '')
        if name in want:
            ids[m.group(2)] = name
        continue
    if line.startswith('#'):
        if t is not None:
            rows[t] = dict(vals)
        t = int(line[1:])
        continue
    if line.startswith('b'):
        v, i = line[1:].split()
    elif line and line[0] in '01xz':
        v, i = line[0], line[1:]
    else:
        continue
    if i in ids:
        vals[ids[i]] = v
if t is not None:
    rows[t] = dict(vals)
for t in sorted(rows):
    r = rows[t]
    print(t, ' '.join('%s=%s' % (k, int(v, 2) if set(v) <= set('01') else v) for k, v in sorted(r.items())))

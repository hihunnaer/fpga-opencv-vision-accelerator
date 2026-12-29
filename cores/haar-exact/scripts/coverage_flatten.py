#!/usr/bin/env python3
"""Module-level union of Verilator coverage data (run by scripts/coverage.sh).

verilator_coverage keys every point by its instance hierarchy (h:) and by the module name
with its parameter suffix (page:v_line/<module>__S..), and its annotation reports a line
as the MINIMUM count over all points of that line.  With several instances of a module
(NENG engines, or the same module in a system run and in a unit test) a line is therefore
reported as uncovered unless EVERY instance executed it, and unit tests can never add
coverage.  This script sums identical points across instances and runs: the key is the
point without h: and n:, page module name without the parameter suffix.  If dropping n:
would merge two different points of the same instance, n: is kept for those.

usage: coverage_flatten.py <out.dat> <in.dat>...
"""
import re
import sys

SUF = re.compile(r'__.*$')      # parameter suffix, e.g. haar_engine__N1_R141_Be_T6


def parse(path):
    out = []
    for ln in open(path, 'rb').read().decode('latin-1').split('\n'):
        if not ln.startswith("C '"):
            continue
        q = ln.rindex("'")
        key, cnt = ln[3:q], int(ln[q + 1:].strip())
        fields = []
        for f in key.split('\x01'):
            if not f:
                continue
            k, _, v = f.partition('\x02')
            fields.append((k, v))
        out.append((fields, cnt))
    return out


def norm(fields, keep_n):
    o = []
    for k, v in fields:
        if k == 'h' or (k == 'n' and not keep_n):
            continue
        if k == 'page':
            a, _, b = v.partition('/')
            v = a + '/' + SUF.sub('', b)
        o.append((k, v))
    return '\x01' + '\x01'.join(k + '\x02' + v for k, v in o)


def main():
    out, ins = sys.argv[1], sys.argv[2:]
    tot = {}
    npts = nkeep = 0
    for p in ins:
        pts = parse(p)
        npts += len(pts)
        # collisions inside one instance when n: is dropped -> keep n: for those
        seen = {}
        for fields, _ in pts:
            h = dict(fields).get('h', '')
            k = (h, norm(fields, False))
            seen[k] = seen.get(k, 0) + 1
        for fields, cnt in pts:
            h = dict(fields).get('h', '')
            keep = seen[(h, norm(fields, False))] > 1
            nkeep += keep
            key = norm(fields, keep)
            tot[key] = tot.get(key, 0) + cnt
    # verilator_coverage 5.020 combines the points of one line as
    #   first point: count = c;  later points: count = (count == 0) ? c : min(count, c)
    # so a 0 followed by a nonzero point is overwritten (the result depends on point order).
    # Writing the points by descending count makes it the true minimum: a line is covered
    # only if every point on it is.
    with open(out, 'wb') as f:
        f.write(b'# SystemC::Coverage-3\n')
        for k in sorted(tot, key=lambda k: (-tot[k], k)):
            f.write(("C '%s' %d\n" % (k, tot[k])).encode('latin-1'))
    print('coverage_flatten: %d files, %d points -> %d module-level points (%d kept n:) -> %s'
          % (len(ins), npts, len(tot), nkeep, out))


if __name__ == '__main__':
    main()

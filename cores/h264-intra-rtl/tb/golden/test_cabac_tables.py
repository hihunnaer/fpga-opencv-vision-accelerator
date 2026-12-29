#!/usr/bin/env python3
"""G2: CABAC tables of golden/cabac_tables.py vs. the tables inside PyAV's bundled libraries.

The libraries are only read here (never copied into the project). Offsets are searched, not hard-coded:
  - init (m, n): libavcodec and libx264 each hold 4 tables of 1024 x (int8 m, int8 n), found by the
    22 bytes of ctxIdx 0..10; the table kind is identified by ctxIdx 11 (I table: (0, 0)).
  - rangeTabLPS [64][4]: libx265 (HEVC uses the same table), found by its first 4 rows.
  - transIdxLPS / transIdxMPS: as the derived state tables FFmpeg (mlps_state, state = 2*pStateIdx +
    valMPS) and x265 (transition[2*pStateIdx + valMPS][bin]) use, both generated here from Table 9-45.
Every value must be equal.  Output: reports/gate_cabac_tables.txt
"""
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import cabac_tables as T  # noqa: E402


def libdir():
    import av
    return os.path.join(os.path.dirname(os.path.dirname(av.__file__)), 'av.libs')


def find_all(d, s):
    out, i = [], d.find(s)
    while i >= 0:
        out.append(i)
        i = d.find(s, i + 1)
    return out


def sb(v):
    return v - 256 if v > 127 else v


def main():
    lines, fails = [], 0
    ld = libdir()
    sig = bytes(v & 0xff for mn in T.INIT_I[:11] for v in mn)
    want = {'I': T.INIT_I, 'idc0': T.INIT_PB[0], 'idc1': T.INIT_PB[1], 'idc2': T.INIT_PB[2]}
    kinds = {(23, 33): 'idc0', (22, 25): 'idc1', (29, 16): 'idc2', (0, 0): 'I'}
    total_checked = 0
    for pat in ('libavcodec*', 'libx264*'):
        libs = glob.glob(os.path.join(ld, pat))
        if not libs:
            lines.append('%s: NOT FOUND' % pat); fails += 1; continue
        d = open(libs[0], 'rb').read()
        offs = find_all(d, sig)
        lines.append('%s: init tables at %s' % (os.path.basename(libs[0]), [hex(o) for o in offs]))
        seen = set()
        for o in offs:
            tab = [(sb(d[o + 2 * c]), sb(d[o + 2 * c + 1])) for c in range(T.NCTX)]
            kind = kinds.get(tab[11])
            if kind is None:
                lines.append('  %s: unknown table kind (ctx 11 = %s)' % (hex(o), tab[11])); fails += 1; continue
            seen.add(kind)
            ref = want[kind]
            ctxs = [c for c in range(T.NCTX) if c != 276 and not (kind == 'I' and 11 <= c <= 59)]
            bad = [(c, ref[c], tab[c]) for c in ctxs if ref[c] != tab[c]]
            total_checked += len(ctxs)
            lines.append('  %-5s %s: %d ctxIdx compared, %d differ%s' % (
                kind, hex(o), len(ctxs), len(bad), (' ' + str(bad[:12])) if bad else ''))
            fails += len(bad)
        if seen != set(want):
            lines.append('  missing kinds: %s' % sorted(set(want) - seen)); fails += 1
    # rangeTabLPS
    x265 = glob.glob(os.path.join(ld, 'libx265*'))
    rflat = bytes(v for row in T.RANGE_LPS for v in row)
    d265 = open(x265[0], 'rb').read() if x265 else b''
    hits = find_all(d265, rflat[:16])
    full = [o for o in hits if d265[o:o + 256] == rflat]
    lines.append('rangeTabLPS: first 4 rows at %s in libx265, full 64x4 table equal at %s' % (
        [hex(o) for o in hits], [hex(o) for o in full]))
    if not full:
        fails += 1
        if hits:
            o = hits[0]
            bad = [(i // 4, i % 4, rflat[i], d265[o + i]) for i in range(256) if rflat[i] != d265[o + i]]
            lines.append('  differences vs first hit: %s' % bad[:16])
    # transIdx, derived forms
    lps, mps = T.TRANS_LPS, T.TRANS_MPS
    x = []
    for p in range(64):
        for m in (0, 1):
            for b in (0, 1):
                x.append(2 * mps[p] + m if b == m else 2 * lps[p] + ((1 - m) if p == 0 else m))
    x = bytes(x)
    f = [0] * 256
    for i in range(64):
        f[128 + 2 * i], f[128 + 2 * i + 1] = 2 * mps[i], 2 * mps[i] + 1
        if i:
            f[128 - 2 * i - 1], f[128 - 2 * i - 2] = 2 * lps[i], 2 * lps[i] + 1
        else:
            f[127], f[126] = 1, 0
    f = bytes(f)
    dav = open(glob.glob(os.path.join(ld, 'libavcodec*'))[0], 'rb').read()
    # states 0..125 (pStateIdx 0..62); pStateIdx 63 is reserved for end_of_slice and stored differently
    h1 = find_all(dav, f[2:254])
    h2 = find_all(d265, x[:252])
    lines.append('transIdx (Table 9-45): FFmpeg mlps_state form (pStateIdx 0..62) found in libavcodec at %s; '
                 'x265 transition form (pStateIdx 0..62) found in libx265 at %s' % (
                     [hex(o) for o in h1], [hex(o) for o in h2]))
    if not h1 or not h2:
        fails += 1
    lines.append('init values compared: %d (m, n) pairs' % total_checked)
    lines.append('G2 %s' % ('PASS' if fails == 0 else 'FAIL (%d)' % fails))
    out = '\n'.join(lines) + '\n'
    os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
    open(os.path.join(ROOT, 'reports', 'gate_cabac_tables.txt'), 'w').write(out)
    print(out, end='')
    return 0 if fails == 0 else 1


if __name__ == '__main__':
    sys.exit(main())

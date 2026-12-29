#!/usr/bin/env python3
"""Decode a SymbiYosys trace (VCD of the ccl_formal harness) into ASCII frames + an event log.

Usage: decode_trace.py trace.vcd [--events]
Each smtbmc step is one clock cycle; values are sampled at the step's time stamp (before the rising edge).
Frames are rebuilt from accepted pixels (i_valid && i_ready && !i_abort at harness position gx,gy).
"""
import sys

STATES = {0: "PIX", 1: "UN1", 2: "UN2", 3: "UN3", 4: "FL1", 5: "FL2", 6: "FRD", 7: "FCHK", 8: "PR0", 9: "PR1",
          10: "PR2", 11: "SCAN", 12: "SWAIT", 13: "UN4", 14: "FL3", 16: "PR3", 17: "FCH1"}


def parse_vcd(path):
    ids, scope, vals, times = {}, [], {}, []
    cur = {}
    t = None
    with open(path) as f:
        it = iter(f.read().split())
        for tok in it:
            if tok == "$scope":
                next(it); scope.append(next(it)); next(it)
            elif tok == "$upscope":
                scope.pop(); next(it)
            elif tok == "$var":
                _typ, _w, code, name = next(it), next(it), next(it), next(it)
                nxt = next(it)
                if nxt != "$end":
                    next(it)
                ids.setdefault(code, []).append(".".join(scope + [name]))
            elif tok.startswith("#"):
                if t is not None:
                    times.append((t, dict(cur)))
                t = int(tok[1:])
            elif tok.startswith("b"):
                code = next(it)
                v = tok[1:]
                cur[code] = int(v, 2) if set(v) <= {"0", "1"} else 0
            elif tok[0] in "01xz" and len(tok) > 1 and tok[1:] in ids:
                cur[tok[1:]] = 1 if tok[0] == "1" else 0
    if t is not None:
        times.append((t, dict(cur)))
    return ids, times


class Trace:
    def __init__(self, path):
        ids, times = parse_vcd(path)
        self.name2code = {}
        for code, names in ids.items():
            for n in names:
                self.name2code[n] = code
        # one sample per step: keep the samples at the smallest time of each step (clock low phase)
        steps = sorted({t for t, _ in times})
        period = min((b - a for a, b in zip(steps, steps[1:]) if b > a), default=1)
        by_t = dict(times)
        # smtbmc VCDs put one time stamp per step (and a half-step for clk): sample at step*period*k
        stamps = [t for t in steps]
        clk = self.code("clk")
        if clk is not None:
            stamps = [t for t in steps if by_t[t].get(clk, 0) == 1] or steps
        self.samples = [by_t[t] for t in stamps]

    def code(self, short):
        for n, c in self.name2code.items():
            if n == "ccl_formal." + short or n.endswith(".ccl_formal." + short):
                return c
        return None

    def v(self, k, short):
        c = self.code(short)
        return None if c is None else self.samples[k].get(c, 0)

    def has(self, short):
        return self.code(short) is not None


def decode(path, events=False):
    tr = Trace(path)
    frames, cur, log = [], {}, []
    out = []
    for k in range(len(tr.samples)):
        g = lambda s: tr.v(k, s) or 0
        valid, ready, abort = g("in_valid"), g("i_ready"), g("i_abort")
        if abort is None:
            abort = 0
        rst = 1 - g("init_done")
        st = g("f_st")
        line = f"step {k:3d}: st={STATES.get(st, st):5s}"
        if rst:
            line += " rst"
        if not rst and valid and ready and abort:
            line += " ABORT accepted"
            frames.append(("aborted", cur)); cur = {}
        elif not rst and valid and ready:
            x, y, b = g("gx"), g("gy"), g("in_bit")
            cur[(x, y)] = b
            cur["W"], cur["H"] = g("cfg_w"), g("cfg_h")
            line += f" accept px({x},{y})={b}"
            if g("i_eof"):
                frames.append(("complete", cur)); cur = {}
        if g("f_mt_we"):
            line += f" MT[{g('f_mt_wa')}]<={g('f_mt_wd')}"
        if st == 7:
            line += f" find cur={g('f_f_cur')} q={g('f_f_q')} dep={g('f_f_dep')} orig={g('f_f_orig')}"
        if st == 1:
            line += f" union hi={g('f_u_hi')} lo={g('f_u_lo')}"
        if g("r_valid"):
            line += f" rec{' LAST' if g('r_last') else ''} {'data=0x%08x' % g('r_data') if tr.has('r_data') else ''}{'' if g('in_r_ready') or g('r_ready') else ' (stalled)'}"
        if g("frame_done"):
            line += " frame_done"
        log.append(line)
    if cur:
        frames.append(("partial", cur))
    for i, (kind, fr) in enumerate(frames):
        if not fr or "W" not in fr:
            out.append(f"frame {i}: {kind} (no pixels)")
            continue
        W, H = fr["W"], fr["H"]
        out.append(f"frame {i}: {kind}, W={W} H={H}  ('#'=fg, '.'=bg, '?'=not yet accepted)")
        for y in range(H):
            out.append("  " + "".join("?" if (x, y) not in fr else ("#" if fr[(x, y)] else ".") for x in range(W)))
    if events:
        out.append("")
        out.extend(log)
    return "\n".join(out)


if __name__ == "__main__":
    print(decode(sys.argv[1], events="--events" in sys.argv))
